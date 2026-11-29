from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from marketing.config import AppError
from marketing.portal import Portal
from marketing.portal_worker import ProductionIssue, Worker, brief_fingerprint
from marketing.production_request import requirements
from marketing.store import file_digest, write_json


class PreviewTests(unittest.TestCase):
    def fixture(self, root, lost=None):
        portal = object.__new__(Portal)
        portal.config = types.SimpleNamespace(root=root, runtime=root / 'runtime')
        portal.root = portal.config.runtime / 'portal'
        path = root / 'draft.mp4'
        path.write_bytes(b'fixture bytes only, not playable media')
        state = {'id': 'job1', 'run_id': 'run1', 'state': 'needs_attention', 'review_pending': True,
                 'script_revision': 0, 'revision': 8, 'preview_id': None, 'preview_sha256': None}
        files, writes, uploaded = [], [], bytearray()
        receipt_path = portal.root / 'job1/preview-run1.json'
        portal.get = lambda _: {'job': dict(state), 'files': [dict(f) for f in files]}

        def call(route, data):
            writes.append((route, data))
            if route == '/jobs/job1/files':
                self.assertEqual(json.loads(receipt_path.read_text())['state'], 'create_pending')
                self.assertEqual(data['kind'], 'preview')
                self.assertEqual(data['runId'], 'run1')
                files.append({'id': 'asset1', 'kind': 'preview', 'name': data['name'], 'size': data['size'],
                              'script_revision': data['scriptRevision'], 'state': 'uploading'})
                if lost == 'create':
                    raise TimeoutError('lost create response')
                return {'id': 'asset1', 'chunkSize': 8}
            if route == '/files/asset1/complete':
                files[0]['state'] = 'ready'
                if lost == 'complete':
                    raise TimeoutError('lost complete response')
                return {'sha256': file_digest(path)}
            if route == '/jobs/job1/stage-preview':
                self.assertEqual(json.loads(receipt_path.read_text())['state'], 'stage_pending')
                if lost != 'stage_unapplied':
                    state.update(preview_id='asset1', preview_sha256=data['sha256'], revision=9)
                if lost in ('stage', 'stage_unapplied'):
                    raise TimeoutError('lost stage response')
                return {'job': dict(state)}
            self.fail('Unexpected write: ' + route)

        def request(route, method=None, raw=None):
            if '/parts/' in route:
                writes.append((route, {'method': method}))
                uploaded.extend(raw)
                return io.BytesIO(b'{}')
            self.assertEqual(route, '/files/asset1')
            return io.BytesIO(bytes(uploaded))

        portal.call, portal.request = call, request
        return portal, path, state, files, writes, uploaded

    @staticmethod
    def runner(command, **kwargs):
        metadata = {'format': {'duration': '45'}, 'streams': [{'codec_type': 'video'}, {'codec_type': 'audio'}]}
        return subprocess.CompletedProcess(command, 0, json.dumps(metadata) if command[0] == 'ffprobe' else '', '')

    def test_private_preview_stays_pending_and_second_call_is_read_only(self):
        with tempfile.TemporaryDirectory() as directory, patch('marketing.portal.subprocess.run', side_effect=self.runner):
            portal, path, state, _, writes, _ = self.fixture(Path(directory))
            result = portal.preview('job1', path, 'run1')
            self.assertEqual(result['state'], 'needs_attention')
            self.assertTrue(result['review_pending'])
            count = len(writes)
            self.assertTrue(portal.preview('job1', path, 'run1')['reconciled'])
            self.assertEqual(len(writes), count)
            self.assertNotIn('reel_id', state)
            self.assertEqual([p for p, _ in writes if 'stage-' in p], ['/jobs/job1/stage-preview'])

    def test_wrong_job_run_state_and_review_flag_never_start_upload(self):
        for field, value in [('id', 'other'), ('run_id', 'oldrun'), ('state', 'delivered'), ('review_pending', False)]:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                portal, path, state, _, writes, _ = self.fixture(Path(directory))
                state[field] = value
                with self.assertRaises(AppError), patch('marketing.portal.subprocess.run') as runner:
                    portal.preview('job1', path, 'run1')
                runner.assert_not_called()
                self.assertEqual(writes, [])

    def test_uncertain_create_is_never_created_or_uploaded_again(self):
        with tempfile.TemporaryDirectory() as directory, patch('marketing.portal.subprocess.run', side_effect=self.runner):
            portal, path, _, files, writes, _ = self.fixture(Path(directory), lost='create')
            with self.assertRaises(TimeoutError):
                portal.preview('job1', path, 'run1')
            self.assertEqual(json.loads((portal.root / 'job1/preview-run1.json').read_text())['state'], 'create_pending')
            for remote_files in (list(files), []):
                files[:] = remote_files
                with self.assertRaises(AppError):
                    portal.preview('job1', path, 'run1')
            self.assertEqual([route for route, _ in writes], ['/jobs/job1/files'])

    def test_completed_upload_and_lost_stage_reconcile_without_repeating_parts(self):
        for lost in ('complete', 'stage', 'stage_unapplied'):
            with self.subTest(lost=lost), tempfile.TemporaryDirectory() as directory, patch('marketing.portal.subprocess.run', side_effect=self.runner):
                portal, path, _, _, writes, _ = self.fixture(Path(directory), lost=lost)
                if lost == 'complete':
                    with self.assertRaises(TimeoutError):
                        portal.preview('job1', path, 'run1')
                elif lost == 'stage_unapplied':
                    with self.assertRaises(AppError):
                        portal.preview('job1', path, 'run1')
                else:
                    self.assertTrue(portal.preview('job1', path, 'run1')['reconciled'])
                before_parts = [p for p, _ in writes if '/parts/' in p]
                if lost == 'stage_unapplied':
                    with self.assertRaises(AppError):
                        portal.preview('job1', path, 'run1')
                else:
                    self.assertEqual(portal.preview('job1', path, 'run1')['state'], 'needs_attention')
                self.assertEqual([p for p, _ in writes if '/parts/' in p], before_parts)
                self.assertEqual(len([p for p, _ in writes if p.endswith('/files')]), 1)
                self.assertEqual(len([p for p, _ in writes if p.endswith('/stage-preview')]), 1)

    def worker_fixture(self, root):
        portal, _, state, _, _, _ = self.fixture(root)
        state.update(title='Title', brief='Brief', references=[], voice_mode='auto', production_requirements=None, script='')
        worker = Worker(portal=portal)
        workspace = worker.runtime / 'workspaces/job1'
        (workspace / 'output').mkdir(parents=True)
        video = workspace / 'output/reel.mp4'
        video.write_bytes(b'existing export fixture')
        brief = {key: state[key] for key in ('id', 'run_id', 'title', 'brief', 'references', 'voice_mode')}
        brief.update(production_requirements=requirements(state), requestedScript='')
        brief['input_fingerprint'] = brief_fingerprint(brief)
        qa = {'status': 'pending', 'input_fingerprint': brief['input_fingerprint'], 'video_sha256': file_digest(video),
              'perceptual_review': {'visual': 'pending', 'listening': 'pending'}}
        write_json(workspace / 'brief.json', brief)
        write_json(workspace / 'output/QA.json', qa)
        write_json(workspace / 'result.json', {'status': 'needs_material', 'summary': 'Revisión pendiente'})
        snapshot_path = worker.runtime / 'job1/pedido.json'
        write_json(snapshot_path, {'job': dict(state)})
        receipt = {'job_id': 'job1', 'run_id': 'run1', 'state': 'needs_attention', 'error_code': 'review_pending',
                   'workspace': str(workspace), 'input_fingerprint': brief['input_fingerprint'],
                   'snapshot_sha256': file_digest(snapshot_path)}
        return worker, receipt, state, workspace

    def test_worker_reuses_exact_export_and_preserves_pending_quality_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            worker, receipt, _, workspace = self.worker_fixture(Path(directory))
            artifacts = {name: (workspace / name).read_bytes() for name in ('output/QA.json', 'result.json', 'brief.json')}
            with patch.object(worker.portal, 'preview', return_value={'state': 'needs_attention'}) as preview:
                self.assertEqual(worker.attach_pending_preview('job1', receipt)['state'], 'needs_attention')
                preview.assert_called_once_with('job1', workspace / 'output/reel.mp4', 'run1')
            self.assertEqual(artifacts, {name: (workspace / name).read_bytes() for name in artifacts})

    def test_worker_rejects_stale_hash_inputs_and_unconfirmed_remote_error(self):
        for changed in ('video', 'brief', 'snapshot', 'receipt', 'remote', 'unknown'):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                worker, receipt, state, workspace = self.worker_fixture(Path(directory))
                if changed == 'video':
                    (workspace / 'output/reel.mp4').write_bytes(b'changed')
                elif changed == 'brief':
                    brief = json.loads((workspace / 'brief.json').read_text())
                    brief['brief'] = 'changed'
                    write_json(workspace / 'brief.json', brief)
                elif changed == 'snapshot':
                    write_json(worker.runtime / 'job1/pedido.json', {'job': {**state, 'run_id': 'old'}})
                elif changed == 'receipt':
                    receipt['input_fingerprint'] = 'wrong'
                elif changed == 'unknown':
                    receipt['remote_state_unknown'] = True
                else:
                    state['brief'] = 'changed'
                with patch.object(worker.portal, 'preview') as preview, self.assertRaises(AppError):
                    worker.attach_pending_preview('job1', receipt)
                preview.assert_not_called()

    def test_preview_failure_preserves_worker_diagnostic_and_does_not_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            worker, _, state, workspace = self.worker_fixture(Path(directory))
            state.update(state='received', run_id=None, revision=1)
            worker.transition = lambda *args: None
            events = []
            snapshot_path = worker.runtime / 'job1/pedido.json'

            def call(route, body):
                events.append(route)
                if route.endswith('/claim'):
                    state.update(state='producing', run_id=body['runId'])
                elif route.endswith('/production-error'):
                    self.assertEqual(body['errorCode'], 'review_pending')
                    state.update(state='needs_attention', review_pending=True)
                return {'job': dict(state)}

            def pull(_):
                write_json(snapshot_path, {'job': dict(state)})
                return {'snapshot': str(snapshot_path)}

            worker.portal.call, worker.portal.pull = call, pull
            worker.executor = lambda *args: events.append('executor')
            worker.validator = lambda _: (_ for _ in ()).throw(ProductionIssue('review_pending', 'Revisión pendiente'))
            brief = json.loads((workspace / 'brief.json').read_text())
            with patch('marketing.portal_worker.find_codex', return_value='codex'), \
                    patch('marketing.portal_worker.prepare_workspace', return_value=brief), \
                    patch('marketing.portal_worker.codex_command', return_value=['codex']), \
                    patch('marketing.portal_worker.activity'), \
                    patch.object(worker, 'attach_pending_preview', side_effect=AppError('Upload failed')) as attach:
                self.assertEqual(worker.process_one(dict(state))['state'], 'needs_attention')
                self.assertEqual(worker.process_one(dict(state))['state'], 'skipped')
                attach.assert_called_once()
            receipt = json.loads(worker.receipt_path('job1').read_text(encoding='utf-8'))
            self.assertEqual(receipt['error_code'], 'review_pending')
            self.assertEqual(receipt['message'], 'Revisión pendiente')
            self.assertEqual(receipt['preview_status'], 'unavailable')
            self.assertEqual(events.count('executor'), 1)


if __name__ == '__main__':
    unittest.main()
