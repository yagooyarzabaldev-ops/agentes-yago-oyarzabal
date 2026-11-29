"""CRM upload boundary tests with offline producers, reviewers and portal doubles."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from marketing.config import AppError
from marketing.crm_worker import CrmWorker
from marketing.portal_worker import ProductionIssue, brief_fingerprint
from marketing.store import file_digest, write_json
from test_crm_content import FakePortal, FakePublisher, fixture_asset_review


class CrmOriginalAssetsGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.portal = FakePortal()
        self.portal.job.update(sourceType='creative', instagramUrl=None, format='reel',
                               instructions='Creame un reel sobre agentes de inteligencia artificial.')
        self.events = []
        self.reviewer = Mock(side_effect=self.review)
        self.validator = Mock(side_effect=self.validate)
        self.worker = CrmWorker(self.portal, self.root, executor=self.execute,
                                output_validator=self.validator, publisher_factory=FakePublisher,
                                asset_reviewer=self.reviewer)
        for name, kwargs in (
                ('find_codex', {'return_value': 'fixture-codex'}),
                ('activity', {}),
                ('prepare_production', {'side_effect': self.prepare})):
            patched = patch('marketing.crm_worker.' + name, **kwargs)
            patched.start()
            self.addCleanup(patched.stop)
        patched = patch('marketing.perceptual_review.review_workspace',
                        side_effect=lambda *args, **kwargs: self.events.append('full_review'))
        self.full_review = patched.start()
        self.addCleanup(patched.stop)

    def prepare(self, root, job, source, review, workspace, run_id):
        (workspace / 'output').mkdir(parents=True)
        brief = {'id': job['id'], 'format': job['format'], 'request': job['instructions']}
        brief['input_fingerprint'] = brief_fingerprint(brief)
        write_json(workspace / 'brief.json', brief)
        return brief

    def execute(self, command, workspace, log_path, stop, *, prompt):
        # These bytes deliberately do not pretend to be a playable media export.
        # Media production and decoding are isolated provider boundaries here.
        for name in ('reel.mp4', 'portada.png', 'portada.jpg', 'imagen.jpg', 'contacto.jpg', 'slide-01.jpg'):
            (workspace / 'output' / name).write_bytes(('Offline media double ' + name).encode())
        (workspace / 'output/copy.txt').write_text('Offline copy fixture.', encoding='utf-8')

    def validate(self, workspace, kind):
        self.events.append('validate')
        filenames = {'reel': 'reel.mp4', 'image': 'imagen.jpg', 'carousel': 'contacto.jpg'}
        paths = {kind: workspace / 'output' / filenames[kind], 'copy': workspace / 'output/copy.txt'}
        evidence = {'sha256': file_digest(paths[kind]), 'visualReview': True}
        if kind == 'reel':
            paths.update(thumbnail=workspace / 'output/portada.png', publication_cover=workspace / 'output/portada.jpg')
            evidence['audioReview'] = True
        elif kind == 'carousel':
            paths['items'] = [workspace / 'output/slide-01.jpg']
            evidence['items'] = [{'index': 0, 'sha256': file_digest(paths['items'][0]), 'visualReview': True}]
        return paths, evidence

    def review(self, workspace, config=None, *, expected_input_fingerprint):
        self.events.append('asset_review')
        self.assertEqual(config.root, self.root.resolve())
        return fixture_asset_review(workspace, config, expected_input_fingerprint=expected_input_fingerprint)

    def generate(self):
        return self.worker.process_one(self.portal.get('job1')['job'])

    def receipt(self):
        return json.loads(self.worker.receipt('job1').read_text(encoding='utf-8'))

    def pending_validator(self, workspace, kind):
        if self.validator.call_count == 1:
            self.events.append('validate_pending')
            raise ProductionIssue('review_pending', 'Fixture pending review.')
        return self.validate(workspace, kind)

    def test_verified_reel_stores_private_gate_receipt_without_expanding_site_contract(self):
        self.assertEqual(self.generate()['state'], 'ready')
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])
        self.reviewer.assert_called_once()
        evidence = self.receipt()['outputEvidence']
        self.assertEqual(evidence['originalAssetsReview']['video_sha256'], evidence['sha256'])
        self.assertEqual(evidence['originalAssetsReviewSha256'], file_digest(evidence['originalAssetsReview']['receipt']))
        self.assertEqual(set(self.portal.job['result']['evidence']['output']), {'sha256', 'visualReview', 'audioReview'})
        self.full_review.assert_not_called()

    def test_pending_review_validates_originals_before_expensive_full_review(self):
        self.validator.side_effect = self.pending_validator
        self.assertEqual(self.generate()['state'], 'ready')
        self.assertEqual(self.events, ['validate_pending', 'asset_review', 'full_review', 'validate'])
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])

    def test_gate_rejection_blocks_full_review_and_every_upload(self):
        self.validator.side_effect = self.pending_validator
        self.reviewer.side_effect = AppError('Fixture: unapproved originals.')
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])
        self.full_review.assert_not_called()
        self.assertEqual(self.validator.call_count, 1)

    def test_needs_material_does_not_launch_either_review_or_upload(self):
        self.validator.side_effect = ProductionIssue('needs_material', 'Fixture missing image material.')
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])
        self.reviewer.assert_not_called()
        self.full_review.assert_not_called()

    def test_gate_hash_must_match_the_actual_export_before_full_review(self):
        self.validator.side_effect = self.pending_validator
        def mismatch(*args, **kwargs):
            return {**self.review(*args, **kwargs), 'video_sha256': '0' * 64}
        self.reviewer.side_effect = mismatch
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])
        self.full_review.assert_not_called()

    def test_final_output_evidence_must_match_the_reviewed_mp4(self):
        def stale_evidence(*args):
            paths, evidence = self.validate(*args)
            return paths, {**evidence, 'sha256': '0' * 64}
        self.validator.side_effect = stale_evidence
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])

    def test_video_change_during_full_review_blocks_every_upload(self):
        self.validator.side_effect = self.pending_validator
        self.full_review.side_effect = lambda workspace, **kwargs: (workspace / 'output/reel.mp4').write_bytes(b'Changed after originals review')
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])

    def test_video_change_during_final_remote_guard_blocks_every_upload(self):
        original_guard = self.worker.guard
        def mutate_video(*args):
            result = original_guard(*args)
            (self.worker.receipt('job1').parent / 'production/output/reel.mp4').write_bytes(b'Changed after final validator')
            return result
        self.worker.guard = mutate_video
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])

    def test_receipt_change_during_final_guard_blocks_every_upload(self):
        original_guard = self.worker.guard
        def mutate_receipt(*args):
            result = original_guard(*args)
            report = self.receipt()['outputEvidence']['originalAssetsReview']
            Path(report['receipt']).write_text('{}', encoding='utf-8')
            return result
        self.worker.guard = mutate_receipt
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(self.portal.uploads, [])

    def test_image_has_no_video_originals_gate(self):
        self.portal.job['format'] = 'image'
        self.assertEqual(self.generate()['state'], 'ready')
        self.assertEqual(self.portal.uploads, ['image'])
        self.reviewer.assert_not_called()
        self.full_review.assert_not_called()

    def test_carousel_has_no_video_originals_gate(self):
        self.portal.job['format'] = 'carousel'
        self.assertEqual(self.generate()['state'], 'ready')
        self.assertEqual(self.portal.uploads, ['carousel', 'image'])
        self.assertFalse(self.portal.job['result']['publicationSupported'])
        self.reviewer.assert_not_called()
        self.full_review.assert_not_called()

    def test_report_requires_fingerprint_originals_and_unchanged_host_receipt(self):
        workspace = self.root / 'fixture/production'
        (workspace / 'output').mkdir(parents=True)
        (workspace / 'output/reel.mp4').write_bytes(b'Offline report boundary fixture')
        report = fixture_asset_review(workspace, expected_input_fingerprint='fixture-fingerprint')
        for changes in ({'input_fingerprint': 'other'}, {'approved': False}, {'unique_originals': 9},
                        {'asset_ids': ['same'] * 10}, {'receipt_sha256': '0' * 64},
                        {'receipt': str(workspace / 'output/forged.json')}, {'method': 'self_declared'}):
            with self.subTest(changes=changes), self.assertRaises(AppError):
                self.worker.assert_asset_review({**report, **changes}, workspace, 'fixture-fingerprint', report['video_sha256'])


if __name__ == '__main__':
    unittest.main()
