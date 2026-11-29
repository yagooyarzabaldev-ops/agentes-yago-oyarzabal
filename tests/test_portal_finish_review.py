import contextlib
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from marketing.config import AppError, Config
from marketing.portal import Portal
from marketing.portal_worker import (ProductionIssue, Worker, authorize_review_revision, brief_fingerprint,
                                     seal_review_revision)
from marketing.production_request import requirements
from marketing.store import file_digest, write_json


class FinishReviewTests(unittest.TestCase):
    def fixture(self, directory):
        root = Path(directory)
        portal = object.__new__(Portal)
        portal.config, portal.root = Config(root=root, env={}), root / 'runtime/portal'
        state = {'id': 'job1', 'run_id': 'run1', 'state': 'needs_attention', 'review_pending': True,
                 'script_revision': 0, 'approved_script_revision': 0, 'revision': 8, 'script': '',
                 'title': 'Title', 'brief': 'Brief', 'references': [], 'voice_mode': 'auto', 'production_requirements': None}
        portal.get = lambda _: {'job': dict(state)}
        workspace = portal.root / 'workspaces/job1'
        (workspace / 'output').mkdir(parents=True)
        video = workspace / 'output/reel.mp4'
        video.write_bytes(b'unit-test export, never actual media')
        script = workspace / 'output/guion.txt'
        script.write_text('Guion documental final del pedido.', encoding='utf-8')
        brief = {k: state[k] for k in ('id', 'run_id', 'title', 'brief', 'references', 'voice_mode')}
        brief.update(requestedScript='', production_requirements=requirements(state))
        brief['input_fingerprint'] = brief_fingerprint(brief)
        write_json(workspace / 'brief.json', brief)
        write_json(workspace / 'output/QA.json', {'input_fingerprint': brief['input_fingerprint'], 'video_sha256': file_digest(video)})
        snapshot_path = portal.root / 'job1/pedido.json'
        write_json(snapshot_path, {'job': dict(state)})
        receipt = {'job_id': 'job1', 'run_id': 'run1', 'state': 'needs_attention', 'error_code': 'review_pending',
                   'workspace': str(workspace), 'input_fingerprint': brief['input_fingerprint'], 'snapshot_sha256': file_digest(snapshot_path)}
        write_json(portal.root / 'receipts/job1.json', receipt)
        write_json(root / 'runtime/portal-review.private.json', {'enabled': True})
        worker = Worker(portal=portal, executor=Mock(side_effect=AssertionError('must not generate')),
                        narrator=Mock(side_effect=AssertionError('must not narrate')))
        worker.transition = Mock()
        paths = {'reel.mp4': video, 'guion.txt': script}
        verification = {'video_sha256': file_digest(video), 'delivery_review': {'review_sha256': 'b' * 64}}
        return worker, state, workspace, receipt, paths, verification

    def test_opted_in_review_runs_once_then_revalidates(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, _, workspace, _, paths, verification = self.fixture(folder)
            worker.validator = Mock(side_effect=[ProductionIssue('review_pending', 'pending'), (paths, verification)])
            worker.reviewer = Mock(return_value={'state': 'reviewed'})
            with patch('marketing.portal_worker.activity', return_value=contextlib.nullcontext()):
                self.assertEqual(worker.review_output(workspace), (paths, verification))
            worker.reviewer.assert_called_once()
            self.assertEqual(worker.validator.call_count, 2)
            worker.executor.assert_not_called()

    def test_missing_opt_in_and_non_review_failures_never_invoke_model(self):
        for reason in ('disabled', 'needs_material'):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as folder:
                worker, _, workspace, _, _, _ = self.fixture(folder)
                worker.reviewer = Mock()
                if reason == 'disabled':
                    write_json(Path(folder) / 'runtime/portal-review.private.json', {'enabled': False})
                worker.validator = Mock(side_effect=ProductionIssue('review_pending' if reason == 'disabled' else reason, 'pending'))
                with self.assertRaises(ProductionIssue):
                    worker.review_output(workspace)
                worker.reviewer.assert_not_called()

    def test_narrator_final_review_pending_reaches_review_and_delivery(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, state, workspace, _, paths, verification = self.fixture(folder)
            worker.receipt_path('job1').unlink()
            state.update(state='received', voice_mode='narrator_lito', run_id=None, review_pending=False)
            events = []
            def call(route, body):
                self.assertTrue(route.endswith('/claim'))
                state.update(state='producing', run_id=body['runId'])
                return {'job': dict(state)}
            def pull(_):
                path = worker.runtime / 'job1/pedido.json'
                write_json(path, {'job': dict(state)})
                return {'snapshot': str(path)}
            def prepare(root, snapshot, target, run_id):
                brief = dict(snapshot['job'], narration_stage='planning')
                brief['input_fingerprint'] = brief_fingerprint(brief)
                write_json(target / 'brief.json', brief)
                write_json(target / 'material/narrator.json', {'test_fixture': True})
                return brief
            def execute(command, target, log_path, should_stop):
                brief = json.loads((target / 'brief.json').read_text(encoding='utf-8'))
                events.append(brief['narration_stage'])
                result = ({'status': 'needs_narration', 'summary': 'Guion preparado.'}
                          if brief['narration_stage'] == 'planning'
                          else {'status': 'needs_material', 'summary': 'Falta completar la revisión de imagen y escucha.'})
                write_json(target / 'result.json', result)
            def validate(target):
                events.append('validate')
                result = json.loads((target / 'result.json').read_text(encoding='utf-8'))
                if result['status'] == 'needs_material':
                    raise ProductionIssue('review_pending', 'Falta revisión completa.')
                return paths, verification
            def review(target, config=None):
                events.append('review')
                self.assertEqual(json.loads((target / 'result.json').read_text(encoding='utf-8'))['status'], 'needs_material')
                write_json(target / 'result.json', {'status': 'ready'})
            def script(*_):
                events.append('script')
                state.update(state='script_approved')
                return {'script_revision': 1}
            def reel(*_, **kwargs):
                events.append('reel')
                state.update(state='delivered')
                return {'state': 'delivered', 'asset_id': 'final1'}
            worker.portal.call, worker.portal.pull = call, pull
            worker.portal.script, worker.portal.reel = script, reel
            worker.executor, worker.validator, worker.reviewer = Mock(side_effect=execute), validate, Mock(side_effect=review)
            worker.narrator = Mock(return_value={'request_sha256': 'a' * 64})
            worker.guard_narrator_job, worker.guard_narration_files = Mock(), Mock()
            with patch('marketing.portal_worker.find_codex', return_value='codex.exe'), \
                    patch('marketing.portal_worker.prepare_workspace', side_effect=prepare), \
                    patch('marketing.portal_worker.narration_request', return_value=({}, 'a' * 64)), \
                    patch('marketing.portal_worker.validate_narration_bundle'), \
                    patch('marketing.portal_worker.activity', return_value=contextlib.nullcontext()):
                result = worker.process_one(dict(state))
            self.assertEqual(result['state'], 'delivered')
            self.assertEqual(events, ['planning', 'render', 'validate', 'review', 'validate', 'script', 'reel'])
            self.assertEqual(worker.executor.call_count, 2)
            worker.narrator.assert_called_once()
            worker.reviewer.assert_called_once()
            self.assertGreaterEqual(worker.guard_narration_files.call_count, 3)

    def test_narrator_review_exception_only_applies_to_final_render(self):
        cases = (('planning', 'needs_material', 'Falta completar la revisión.', 'review_pending'),
                 ('render', 'needs_material', 'Falta una grabación de voz.', 'needs_material'),
                 ('render', 'needs_material', 'Falta ffmpeg.', 'production_incomplete'),
                 ('render', 'needs_material', 'Falta completar la revisión.', 'execution_blocked'),
                 ('render', 'needs_narration', 'Otra voz.', 'narrator_repeat_forbidden'),
                 ('render', 'unknown', 'Estado inválido.', 'result_invalid'))
        for stage, status, summary, expected_code in cases:
            with self.subTest(stage=stage, code=expected_code), tempfile.TemporaryDirectory() as folder:
                worker, state, workspace, receipt, _, _ = self.fixture(folder)
                receipt['planning_fingerprint'] = receipt['input_fingerprint']
                write_json(workspace / 'material/narrator.json', {'test_fixture': True})
                write_json(workspace / 'result.json', {'status': status if stage == 'planning' else 'needs_narration',
                                                      'summary': summary})
                worker.narrator = Mock(return_value={'request_sha256': 'a' * 64})
                worker.guard_narrator_job, worker.guard_narration_files = Mock(), Mock()
                worker.reviewer = Mock()
                def render(command, target, log_path, should_stop):
                    write_json(target / 'result.json', {'status': status, 'summary': summary})
                    if expected_code == 'execution_blocked':
                        log_path.write_text('sandbox: read-only\nexec_command Rejected: blocked by policy\n', encoding='utf-8')
                worker.executor = Mock(side_effect=render)
                with patch('marketing.portal_worker.narration_request', return_value=({}, 'a' * 64)), \
                        patch('marketing.portal_worker.validate_narration_bundle'), \
                        patch('marketing.portal_worker.activity', return_value=contextlib.nullcontext()), \
                        self.assertRaises(ProductionIssue) as caught:
                    worker.narrate_and_render('codex.exe', workspace, {'job': state}, receipt,
                                             worker.receipt_path('job1'), worker.runtime / 'receipts/job1.codex.log')
                self.assertEqual(caught.exception.code, expected_code)
                worker.reviewer.assert_not_called()
                worker.guard_narration_files.assert_not_called()
                if stage == 'planning':
                    worker.narrator.assert_not_called()
                    worker.executor.assert_not_called()

    def test_finish_existing_export_delivers_without_rerender_and_keeps_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, state, workspace, original, paths, verification = self.fixture(folder)
            before = file_digest(paths['reel.mp4'])
            worker.validator = Mock(side_effect=[ProductionIssue('review_pending', 'pending'), (paths, verification)])
            worker.reviewer = Mock(return_value={'state': 'reviewed'})
            def continue_review(*args):
                state.update(state='script_approved', review_pending=False, script_revision=1)
                return dict(state)
            worker.portal.continue_review = Mock(side_effect=continue_review)
            worker.portal.reel = Mock(return_value={'state': 'delivered', 'asset_id': 'final1'})
            with patch('marketing.portal_worker.activity', return_value=contextlib.nullcontext()):
                result = worker.finish_review('job1')
            self.assertEqual(result['state'], 'delivered')
            self.assertEqual(before, file_digest(paths['reel.mp4']))
            self.assertEqual(json.loads((worker.runtime / 'review-completions/job1/run1.original-receipt.json').read_text(encoding='utf-8')), original)
            self.assertEqual(json.loads(worker.receipt_path('job1').read_text(encoding='utf-8'))['state'], 'delivered')
            worker.executor.assert_not_called()
            worker.narrator.assert_not_called()
            worker.portal.continue_review.assert_called_once_with('job1', 'run1', paths['guion.txt'], before, 'b' * 64)

    def test_stale_request_or_failed_review_never_continues_or_delivers(self):
        for problem in ('remote_change', 'remote_script', 'review_rejected'):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as folder:
                worker, state, _, _, _, _ = self.fixture(folder)
                worker.reviewer = Mock(side_effect=AppError('Revisión encontró un defecto de audio.'))
                worker.validator = Mock(side_effect=ProductionIssue('review_pending', 'pending'))
                worker.portal.continue_review, worker.portal.reel = Mock(), Mock()
                if problem == 'remote_change':
                    state['brief'] = 'Changed request'
                elif problem == 'remote_script':
                    state.update(script_revision=1, script='Un nuevo guion editado después del montaje.')
                with patch('marketing.portal_worker.activity', return_value=contextlib.nullcontext()), self.assertRaises(AppError):
                    worker.finish_review('job1')
                worker.portal.continue_review.assert_not_called()
                worker.portal.reel.assert_not_called()
                self.assertEqual(json.loads(worker.receipt_path('job1').read_text(encoding='utf-8'))['state'], 'needs_attention')

    def prepare_editorial_fixture(self, folder):
        worker, state, workspace, receipt, paths, verification = self.fixture(folder)
        state.update(script='es muy pobre pero va por buen camino', script_revision=1,
                     approved_script_revision=1, revision=10)
        write_json(workspace / 'output/plan.json', {'scenes': ['original']})
        write_json(worker.runtime / 'job1/preview-run1.json',
                   {'job_id': 'job1', 'run_id': 'run1', 'state': 'staged', 'sha256_verified': True,
                    'sha256': verification['video_sha256'], 'asset_id': 'old-preview'})
        with patch('marketing.portal_worker.read_status', return_value={'running': False}):
            prepared = authorize_review_revision(Path(folder), 'job1', 'Mejorar montaje y entregar, autorizado.',
                                                 portal=worker.portal)
        self.assertEqual(prepared['state'], 'revision_prepared')
        return worker, state, workspace, receipt, paths, verification

    def replace_and_seal(self, worker, workspace, paths):
        paths['reel.mp4'].write_bytes(b'new editorial export with improved montage')
        write_json(workspace / 'output/plan.json', {'scenes': ['improved', 'ending']})
        qa = json.loads((workspace / 'output/QA.json').read_text(encoding='utf-8'))
        qa.update(video_sha256=file_digest(paths['reel.mp4']), perceptual_review={'status': 'pending'})
        write_json(workspace / 'output/QA.json', qa)
        with patch('marketing.portal_worker.read_status', return_value={'running': False}):
            result = seal_review_revision(worker.root, 'job1', portal=worker.portal)
        self.assertEqual(result['state'], 'revision_sealed')

    def test_authorized_editorial_revision_preserves_feedback_and_delivers_new_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, state, workspace, receipt, paths, verification = self.prepare_editorial_fixture(folder)
            old_sha, feedback = verification['video_sha256'], state['script']
            receipt_bytes = worker.receipt_path('job1').read_bytes()
            with self.assertRaises(AppError):
                worker.guard_existing_export('job1', receipt)
            self.replace_and_seal(worker, workspace, paths)
            new_sha = file_digest(paths['reel.mp4'])
            self.assertNotEqual(old_sha, new_sha)
            self.assertEqual(worker.receipt_path('job1').read_bytes(), receipt_bytes)
            archive = worker.runtime / 'review-revisions/job1/run1'
            self.assertEqual((archive / 'receipt.json').read_bytes(), receipt_bytes)
            marker = json.loads(archive.with_suffix('.json').read_text(encoding='utf-8'))
            self.assertEqual(marker['feedback']['script'], feedback)
            self.assertEqual(marker['feedback']['script_revision'], 1)
            self.assertEqual(marker['original_video_sha256'], old_sha)
            self.assertEqual(marker['sealed']['reel.mp4'], new_sha)
            self.assertEqual(json.loads((archive / 'sealed-QA.json').read_text(encoding='utf-8'))['perceptual_review']['status'], 'pending')

            # Only the actual review step updates current QA; the pending snapshot stays intact.
            def review_output(_):
                qa = json.loads((workspace / 'output/QA.json').read_text(encoding='utf-8'))
                qa['test_review_completed'] = True
                write_json(workspace / 'output/QA.json', qa)
                return paths, dict(verification, video_sha256=new_sha)
            worker.review_output = Mock(side_effect=review_output)
            worker.portal.continue_review = Mock(return_value=dict(state, state='script_approved', script_revision=2))
            worker.portal.reel = Mock(return_value={'state': 'delivered', 'asset_id': 'new-final'})
            self.assertEqual(worker.finish_review('job1')['state'], 'delivered')
            worker.portal.continue_review.assert_called_once_with('job1', 'run1', paths['guion.txt'], new_sha,
                'b' * 64, superseded_preview_sha=old_sha)
            worker.executor.assert_not_called()
            worker.narrator.assert_not_called()

    def test_authorized_revision_rejects_stale_or_mutated_inputs(self):
        for problem in ('feedback', 'revision', 'run', 'manifest_feedback_hash', 'video', 'plan', 'script',
                        'snapshot', 'brief', 'receipt_archive', 'sealed_qa_archive'):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as folder:
                worker, state, workspace, receipt, paths, _ = self.prepare_editorial_fixture(folder)
                self.replace_and_seal(worker, workspace, paths)
                marker_path = worker.review_revision_path('job1', 'run1')
                if problem == 'feedback':
                    state['script'] += ' pero hay otra indicación'
                elif problem == 'revision':
                    state['revision'] += 1
                elif problem == 'run':
                    state['run_id'] = 'run2'
                elif problem == 'manifest_feedback_hash':
                    marker = json.loads(marker_path.read_text(encoding='utf-8'))
                    marker['feedback']['script'] = 'different feedback'
                    write_json(marker_path, marker)
                elif problem == 'video':
                    paths['reel.mp4'].write_bytes(b'changed again')
                    qa = json.loads((workspace / 'output/QA.json').read_text(encoding='utf-8'))
                    qa['video_sha256'] = file_digest(paths['reel.mp4'])
                    write_json(workspace / 'output/QA.json', qa)
                else:
                    targets = {'plan': workspace / 'output/plan.json', 'script': paths['guion.txt'],
                               'snapshot': worker.runtime / 'job1/pedido.json', 'brief': workspace / 'brief.json',
                               'receipt_archive': marker_path.with_suffix('') / 'receipt.json',
                               'sealed_qa_archive': marker_path.with_suffix('') / 'sealed-QA.json'}
                    target = targets[problem]
                    target.write_bytes(target.read_bytes() + b' ')
                worker.review_output = Mock()
                worker.portal.continue_review, worker.portal.reel = Mock(), Mock()
                with self.assertRaises(AppError):
                    worker.finish_review('job1')
                worker.review_output.assert_not_called()
                worker.portal.continue_review.assert_not_called()
                worker.portal.reel.assert_not_called()

    def test_revision_preparation_and_seal_never_overwrite_or_run_with_worker(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, _, workspace, _, paths, _ = self.prepare_editorial_fixture(folder)
            path = worker.review_revision_path('job1', 'run1')
            before = path.read_bytes()
            with patch('marketing.portal_worker.read_status', return_value={'running': False}), self.assertRaises(AppError):
                authorize_review_revision(Path(folder), 'job1', 'another reason', portal=worker.portal)
            with patch('marketing.portal_worker.read_status', return_value={'running': True}), self.assertRaises(AppError):
                seal_review_revision(Path(folder), 'job1', portal=worker.portal)
            self.assertEqual(path.read_bytes(), before)
            self.replace_and_seal(worker, workspace, paths)
            with patch('marketing.portal_worker.read_status', return_value={'running': False}), self.assertRaises(AppError):
                seal_review_revision(Path(folder), 'job1', portal=worker.portal)

    def test_revision_reconciliation_retains_exact_source_feedback(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, state, workspace, receipt, paths, verification = self.prepare_editorial_fixture(folder)
            self.replace_and_seal(worker, workspace, paths)
            completion = {'runId': 'run1', 'videoSha256': file_digest(paths['reel.mp4']),
                          'supersededPreviewSha256': verification['video_sha256'],
                          'sourceScript': state['script'], 'sourceScriptRevision': 1}
            state.update(state='script_approved', script_revision=2, approved_script_revision=2,
                         revision=11, script=paths['guion.txt'].read_text(encoding='utf-8'),
                         review_pending=False, review_completion=completion)
            receipt.update(review_completion_error='TimeoutError', review_completion_attempt_at='test')
            self.assertEqual(worker.guard_existing_export('job1', receipt, allow_continued=True)[0], workspace)
            completion['sourceScript'] = 'different observation'
            with self.assertRaises(AppError):
                worker.guard_existing_export('job1', receipt, allow_continued=True)

    def test_feedback_change_during_review_prevents_continuation(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, state, workspace, _, paths, verification = self.prepare_editorial_fixture(folder)
            self.replace_and_seal(worker, workspace, paths)
            def review(_):
                state.update(revision=11, script='otra corrección')
                return paths, dict(verification, video_sha256=file_digest(paths['reel.mp4']))
            worker.review_output = Mock(side_effect=review)
            worker.portal.continue_review, worker.portal.reel = Mock(), Mock()
            with self.assertRaises(AppError):
                worker.finish_review('job1')
            worker.portal.continue_review.assert_not_called()
            worker.portal.reel.assert_not_called()

    def test_lost_continuation_response_reconciles_without_second_write(self):
        for applied in (True, False):
            with self.subTest(applied=applied), tempfile.TemporaryDirectory() as folder:
                worker, state, _, _, paths, verification = self.fixture(folder)
                portal = worker.portal
                writes = []
                sha = verification['video_sha256']
                def call(route, body):
                    writes.append((route, body))
                    receipt = json.loads((portal.root / 'job1/continue-review-run1.json').read_text(encoding='utf-8'))
                    self.assertEqual(receipt['state'], 'continue_pending')
                    if applied:
                        state.update(state='script_approved', script_revision=1, approved_script_revision=1,
                                     script=paths['guion.txt'].read_text(encoding='utf-8'),
                                     review_completion={'runId': 'run1', 'videoSha256': sha, 'reviewSha256': 'b'*64, 'scriptRevision': 1})
                    raise TimeoutError('lost response')
                portal.call = call
                if applied:
                    self.assertEqual(portal.continue_review('job1', 'run1', paths['guion.txt'], sha, 'b'*64)['script_revision'], 1)
                    portal.continue_review('job1', 'run1', paths['guion.txt'], sha, 'b'*64)
                else:
                    for _ in range(2):
                        with self.assertRaises(AppError):
                            portal.continue_review('job1', 'run1', paths['guion.txt'], sha, 'b'*64)
                self.assertEqual(len(writes), 1)

    def test_uncertain_thumbnail_creation_is_not_repeated(self):
        with tempfile.TemporaryDirectory() as folder:
            worker, _, workspace, _, _, _ = self.fixture(folder)
            cover = workspace / 'output/portada.png'
            cover.write_bytes(b'unit-test thumbnail')
            portal = worker.portal
            portal.call = Mock(side_effect=TimeoutError('lost create'))
            with self.assertRaises(TimeoutError):
                portal.thumbnail('job1', cover, 1, file_digest(cover))
            with self.assertRaises(AppError):
                portal.thumbnail('job1', cover, 1, file_digest(cover))
            portal.call.assert_called_once()


if __name__ == '__main__':
    unittest.main()
