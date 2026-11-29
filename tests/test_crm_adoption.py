"""Explicit CRM adoption with immutable temporary artifacts and fake providers only."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from marketing.config import AppError
from marketing.crm_worker import CrmWorker, main
from marketing.perceptual_review import PerceptualReviewError
from marketing.portal_worker import ProductionIssue, brief_fingerprint
from marketing.store import file_digest, write_json
from test_crm_content import FakePortal, FakePublisher, fixture_asset_review


class AdoptionPortal(FakePortal):
    def get(self, job_id):
        return {'job': copy.deepcopy(self.parent if job_id == 'parent' else self.job)}

    def operation(self, job, action, run_id, **body):
        if job['id'] != self.job['id']:
            raise AssertionError('The failed parent must never be mutated remotely.')
        if action == 'update' and body.get('referenceEvidence'):
            source = body['referenceEvidence']
            body['referenceEvidence'] = {key: source[key] for key in ('url', 'kind', 'sha256', 'visualReview', 'framesAnalyzed', 'hasAudio')}
            body['referenceEvidence']['audioReview'] = source.get('audioReview') is True
        try:
            return super().operation(job, action, run_id, **body)
        finally:
            if action == 'result' and self.job['state'] == 'ready':
                self.job['result']['sha256'] = body['evidence']['output']['sha256']


class CrmAdoptionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.portal = AdoptionPortal()
        FakePublisher.writes = []
        self.portal.job.update(id='child', chatId='own-chat', messageId='child-message', sourceType='instagram',
                               requestedFormat='reel', format='reel', instructions='Una versión original. No publiques.',
                               result=None, publication=None, publishRequestId=None, referenceEvidence=None)
        self.portal.parent = {**copy.deepcopy(self.portal.job), 'id': 'parent', 'messageId': 'parent-message',
                              'state': 'canceled', 'revision': 5}
        self.workspace = self.root / 'runtime/crm-content/parent/production'
        (self.workspace / 'output').mkdir(parents=True)
        for name in ('reel.mp4', 'portada.png', 'portada.jpg', 'guion.txt', 'copy.txt'):
            (self.workspace / 'output' / name).write_bytes(('Offline fixture ' + name).encode())
        write_json(self.workspace / 'output/plan.json', {'fixture': 'offline plan'})
        write_json(self.workspace / 'output/QA.json', {'status': 'needs_material', 'fixture': 'pending fake review'})
        write_json(self.workspace / 'result.json', {'status': 'needs_material'})
        write_json(self.workspace / 'source-review.json', {'fixture': 'offline source review'})
        source = {'url': self.portal.job['instagramUrl'], 'kind': 'reel', 'sha256': 'a' * 64}
        write_json(self.workspace / 'source.json', source)
        self.evidence = {**source, 'visualReview': True, 'framesAnalyzed': 1, 'hasAudio': False,
                         'resolvedUrl': source['url'], 'acquisition': 'offline_fixture'}
        self.portal.parent['referenceEvidence'] = {**source, 'visualReview': True, 'framesAnalyzed': 1,
                                                   'hasAudio': False, 'audioReview': False}
        brief = {'id': 'parent', 'run_id': 'old-run', 'organizationId': self.portal.organization,
                 'channel': 'crm', 'format': 'reel', 'source': source,
                 'source_review_sha256': file_digest(self.workspace / 'source-review.json')}
        brief['input_fingerprint'] = brief_fingerprint(brief)
        write_json(self.workspace / 'brief.json', brief)
        write_json(self.workspace.parent / 'production-assets.json', {'fixture': 'offline registry'})
        self.sha = file_digest(self.workspace / 'output/reel.mp4')
        self.report = fixture_asset_review(self.workspace, expected_input_fingerprint=brief['input_fingerprint'])
        original_job = {**self.portal.parent, 'state': 'resolving', 'runId': 'old-run', 'referenceEvidence': None}
        self.parent = {'id': 'parent', 'runId': 'old-run', 'state': 'failed', 'stage': 'producing', 'kind': 'reel',
                       'job': original_job, 'workspace': str(self.workspace), 'sourceEvidence': self.evidence,
                       'input_fingerprint': brief['input_fingerprint'], 'originalAssetsReview': self.report,
                       'detail': 'Offline fixture: the full review was uncertain.'}
        write_json(self.workspace.parent / 'production.json', self.parent)
        self.parent_before = (self.workspace.parent / 'production.json').read_bytes()
        self.qa_before = (self.workspace / 'output/QA.json').read_bytes()
        self.reviewed = False
        self.source_validator = Mock(return_value=({}, self.evidence))
        self.saved_validator = Mock(side_effect=self.saved_gate)
        self.generator, self.resolver, self.paid_assets = Mock(), Mock(), Mock()
        probe = patch('marketing.crm_worker.process_probe', return_value=(True, 'offline-test'))
        probe.start(); self.addCleanup(probe.stop)
        self.worker = CrmWorker(self.portal, self.root, executor=self.generator, resolver=self.resolver,
                                source_validator=self.source_validator, output_validator=self.output,
                                asset_reviewer=self.paid_assets, asset_review_validator=self.saved_validator,
                                publisher_factory=FakePublisher)
        activity = patch('marketing.crm_worker.activity')
        activity.start(); self.addCleanup(activity.stop)
        review = patch('marketing.perceptual_review.review_workspace', side_effect=self.review)
        self.full_review = review.start(); self.addCleanup(review.stop)

    def saved_gate(self, workspace, report, config=None, *, expected_input_fingerprint):
        self.assertEqual(workspace, self.workspace)
        self.assertEqual(report, self.report)
        self.assertEqual(expected_input_fingerprint, self.parent['input_fingerprint'])
        return report

    def output(self, workspace, kind):
        if not self.reviewed:
            raise ProductionIssue('review_pending', 'Offline fixture pending full review.')
        paths = {'reel': workspace / 'output/reel.mp4', 'thumbnail': workspace / 'output/portada.png',
                 'publication_cover': workspace / 'output/portada.jpg', 'copy': workspace / 'output/copy.txt'}
        return paths, {'sha256': file_digest(paths['reel']), 'visualReview': True, 'audioReview': True}

    def review(self, workspace, config=None):
        self.reviewed = True
        write_json(workspace / 'output/QA.json', {'status': 'ready', 'fixture': 'Mocked, not actual perception'})
        write_json(workspace / 'result.json', {'status': 'ready'})

    def adopt(self):
        return self.worker.adopt_review('parent', 'child', self.sha)

    def test_adopts_with_new_run_shared_delivery_and_no_generation_or_repaid_assets(self):
        self.assertEqual(self.adopt()['state'], 'ready')
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])
        self.generator.assert_not_called(); self.resolver.resolve.assert_not_called(); self.paid_assets.assert_not_called()
        self.full_review.assert_called_once()
        self.assertGreaterEqual(self.saved_validator.call_count, 4)
        self.assertEqual((self.workspace.parent / 'production.json').read_bytes(), self.parent_before)
        record = json.loads(self.worker.receipt('child').read_text())
        self.assertEqual(Path(record['workspace']), self.workspace)
        self.assertEqual(record['adoption']['sourceId'], 'parent')
        self.assertNotEqual(record['runId'], 'old-run')
        self.assertTrue(Path(record['package']).is_relative_to(self.worker.receipt('child').parent))
        self.assertEqual((self.worker.receipt('child').parent / 'adoption-source/QA.json').read_bytes(), self.qa_before)
        self.assertEqual(record['outputEvidence']['sha256'], self.sha)
        self.assertIsNone(self.portal.job['publishRequestId'])
        self.assertEqual(FakePublisher.writes, [])

    def test_each_request_identity_field_must_match_literally(self):
        for field in ('organizationId', 'chatId', 'sourceType', 'instagramUrl', 'instructions', 'requestedFormat'):
            original = self.portal.job[field]
            with self.subTest(field=field):
                self.portal.job[field] = 'changed'
                with self.assertRaises(AppError): self.adopt()
                self.portal.job[field] = original
        self.assertEqual(self.portal.operations, [])
        self.full_review.assert_not_called()

    def test_wrong_sha_changed_brief_or_source_evidence_block_before_claim(self):
        with self.assertRaises(AppError): self.worker.adopt_review('parent', 'child', '0' * 64)
        self.source_validator.return_value = ({}, {**self.evidence, 'sha256': 'b' * 64})
        with self.assertRaises(AppError): self.adopt()
        self.source_validator.return_value = ({}, self.evidence)
        write_json(self.workspace / 'brief.json', {'id': 'changed'})
        with self.assertRaises(AppError): self.adopt()
        self.assertEqual(self.portal.operations, [])

    def test_every_persisted_remote_source_evidence_field_must_match(self):
        reference = self.portal.parent['referenceEvidence']
        for key in reference:
            original = reference[key]
            reference[key] = 'changed'
            with self.subTest(key=key), self.assertRaises(AppError): self.adopt()
            reference[key] = original
        self.assertEqual(self.portal.operations, [])

    def test_parent_receipt_change_during_review_blocks_delivery(self):
        def changed(*args, **kwargs):
            self.review(*args, **kwargs)
            write_json(self.workspace.parent / 'production.json', {**self.parent, 'detail': 'changed'})
        self.full_review.side_effect = changed
        self.assertEqual(self.adopt()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])

    def test_video_change_during_review_blocks_delivery(self):
        def changed(*args, **kwargs):
            self.review(*args, **kwargs)
            (self.workspace / 'output/reel.mp4').write_bytes(b'Changed export')
        self.full_review.side_effect = changed
        self.assertEqual(self.adopt()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])

    def test_cancellation_during_review_prevents_all_uploads(self):
        def cancel(*args, **kwargs):
            self.review(*args, **kwargs)
            self.portal.job.update(state='canceled', runId=None)
        self.full_review.side_effect = cancel
        self.assertEqual(self.adopt()['state'], 'canceled')
        self.assertEqual(self.portal.uploads, [])
        self.assertEqual((self.workspace.parent / 'production.json').read_bytes(), self.parent_before)

    def test_cancellation_during_final_saved_asset_check_prevents_upload(self):
        checks_after_review = 0
        def cancel(workspace, report, config=None, *, expected_input_fingerprint):
            nonlocal checks_after_review
            value = self.saved_gate(workspace, report, config, expected_input_fingerprint=expected_input_fingerprint)
            if self.reviewed:
                checks_after_review += 1
                if checks_after_review == 2:
                    self.portal.job.update(state='canceled', runId=None)
            return value
        self.saved_validator.side_effect = cancel
        self.assertEqual(self.adopt()['state'], 'canceled')
        self.assertEqual(self.portal.uploads, [])

    def test_duplicate_completed_command_does_not_review_or_upload_twice(self):
        self.adopt()
        self.assertTrue(self.adopt()['alreadyAdopted'])
        self.full_review.assert_called_once()
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])

    def test_duplicate_command_rejects_changed_remote_or_local_video_hash(self):
        self.adopt()
        self.portal.job['result']['sha256'] = '0' * 64
        with self.assertRaises(AppError): self.adopt()
        self.portal.job['result']['sha256'] = self.sha
        (self.workspace / 'output/reel.mp4').write_bytes(b'Changed after delivery')
        with self.assertRaises(AppError): self.adopt()
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])
        self.full_review.assert_called_once()

    def test_already_reviewed_workspace_reuses_complete_evidence_without_paid_review(self):
        self.review(self.workspace)
        self.assertEqual(self.adopt()['state'], 'ready')
        self.full_review.assert_not_called()
        self.paid_assets.assert_not_called()
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])

    def test_uncertain_review_remains_failed_and_command_does_not_retry_it(self):
        self.full_review.side_effect = PerceptualReviewError('review_uncertain', 'Offline uncertain response.')
        self.assertEqual(self.adopt()['state'], 'failed')
        with self.assertRaises(AppError): self.adopt()
        self.full_review.assert_called_once()
        self.assertEqual(self.portal.uploads, [])

    def test_uncertain_upload_is_never_repeated(self):
        self.portal.upload = Mock(side_effect=AppError('Offline uncertain upload.'))
        self.assertEqual(self.adopt()['state'], 'failed')
        with self.assertRaises(AppError): self.adopt()
        self.portal.upload.assert_called_once()
        self.full_review.assert_called_once()

    def test_existing_uncertain_upload_blocks_before_claim(self):
        for folder in (self.workspace.parent, self.worker.receipt('child').parent):
            path = folder / 'upload-fixture-reel.json'
            write_json(path, {'state': 'uploading'})
            with self.assertRaises(AppError): self.adopt()
            path.unlink()
        self.assertEqual(self.portal.operations, [])

    def test_publishing_ready_or_authorized_parent_and_child_are_never_adopted(self):
        for job in (self.portal.parent, self.portal.job):
            original = copy.deepcopy(job)
            for changes in ({'state': 'ready'}, {'state': 'publishing'}, {'publishRequestId': 'prior-command'},
                            {'result': {'assetId': 'prior'}}, {'publication': {'url': 'prior'}}, {'publicationFingerprint': 'a' * 64}):
                job.update(changes)
                with self.subTest(changes=changes), self.assertRaises(AppError): self.adopt()
                job.clear(); job.update(copy.deepcopy(original))
        self.assertEqual(self.portal.operations, [])

    def test_saved_gate_validation_failure_prevents_claim_and_full_review(self):
        self.saved_validator.side_effect = AppError('Original receipt changed.')
        with self.assertRaises(AppError): self.adopt()
        self.assertEqual(self.portal.operations, [])
        self.full_review.assert_not_called()

    def test_worker_lock_prevents_concurrent_adoption(self):
        with self.worker.store.lock('crm-worker'), self.assertRaises(AppError):
            self.adopt()
        self.assertEqual(self.portal.operations, [])

    def test_lost_delivery_response_reconciles_without_upload_retry(self):
        self.portal.lose_delivery = True
        self.assertEqual(self.adopt()['state'], 'ready')
        self.assertTrue(self.adopt()['alreadyAdopted'])
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])

    def test_child_change_after_claim_is_rejected_before_review(self):
        operation = self.portal.operation
        def mutate(job, action, run_id, **body):
            result = operation(job, action, run_id, **body)
            if action == 'claim': self.portal.job['instructions'] = 'Changed after reservation'
            return result
        self.portal.operation = mutate
        self.assertEqual(self.adopt()['state'], 'failed')
        self.full_review.assert_not_called()
        self.assertEqual(self.portal.uploads, [])

    def test_cli_requires_all_explicit_adoption_arguments(self):
        with patch('marketing.crm_worker.CrmWorker') as worker, patch('sys.stderr'):
            with self.assertRaises(SystemExit): main(['adopt-review', '--from', 'parent'])
            worker.assert_not_called()


if __name__ == '__main__':
    unittest.main()
