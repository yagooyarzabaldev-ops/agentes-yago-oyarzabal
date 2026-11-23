from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from marketing.config import AppError
from marketing.portal_worker import (MUSIC_PATH, SOURCE_FILES, Worker, clean_environment, codex_command,
                                     prepare_workspace, read_status, safe_target, validate_output)
from marketing.store import file_digest, write_json


class PortalWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def valid_output(self):
        root = self.root / 'workspace'
        (root / 'output').mkdir(parents=True)
        (root / 'images').mkdir()
        for name in ('reel.mp4', 'guion.txt', 'subtitulos.srt', 'portada.png', 'copy.txt', 'plan.json', 'procedencia.json'):
            (root / 'output' / name).write_bytes(b'fixture artifact for independent tests only, not media')
        music = root / MUSIC_PATH
        music.parent.mkdir(parents=True)
        music.write_bytes(b'music source fixture')
        (root / 'voice.wav').write_bytes(b'clean voice fixture')
        (root / 'picture.mp4').write_bytes(b'picture fixture')
        images = []
        for number in range(10):
            path = root / 'images' / f'{number}.png'
            path.write_bytes(bytes([number]) * 64)
            images.append({'path': f'images/{number}.png', 'sha256': file_digest(path)})
        write_json(root / 'brief.json', {'input_fingerprint': 'fingerprint'})
        write_json(root / 'result.json', {'status': 'ready', 'summary': 'Fixture'})
        qa = {'status': 'ready', 'summary': 'Fixture', 'video_sha256': file_digest(root / 'output/reel.mp4'),
              'input_fingerprint': 'fingerprint', 'blocking_issues': [], 'images': images,
              'music_source_sha256': file_digest(music), 'music_start_seconds': 0, 'music_looped': False,
              'clean_voice_path': 'voice.wav', 'picture_without_music_path': 'picture.mp4',
              'checks': [{'name': 'fixture check', 'evidence': 'fixture evidence'}],
              'perceptual_review': {'visual': 'pending', 'listening': 'pending', 'limits': 'fixture, no perceptual review'}}
        write_json(root / 'output/QA.json', qa)
        metadata = {'streams': [{'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920, 'avg_frame_rate': '30/1'},
                                 {'codec_type': 'audio', 'codec_name': 'aac'}], 'format': {'duration': '67'}}
        def runner(command, **kwargs):
            return subprocess.CompletedProcess(command, 0, json.dumps(metadata) if command[0] == 'ffprobe' else '', '')
        return root, qa, runner

    def test_paths_reject_escape_and_symlink(self):
        for name in ('../outside', '/absolute', 'C:/secret', 'nested\\file', ''):
            with self.subTest(name=name), self.assertRaises(AppError):
                safe_target(self.root, name)
        outside = self.root / 'outside'
        outside.mkdir()
        link = self.root / 'link'
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            return
        with self.assertRaises(AppError):
            safe_target(self.root, 'link/value')

    def test_child_environment_and_command_do_not_receive_project_credentials(self):
        env = clean_environment({'PATH': 'bin', 'OPENAI_API_KEY': 'secret', 'PORTAL_SERVICE_TOKEN': 'secret', 'AWS_ACCESS_KEY_ID': 'secret',
                                 'CODEX_HOME': 'home', 'CODEX_APP_RUNTIME_CLI_PATH': 'runtime', 'COMPOSIO_KEY': 'secret',
                                 'MARKETING_PROGRESS_FILE': 'private', 'USERPROFILE': 'profile'})
        self.assertEqual(env, {'PATH': 'bin', 'CODEX_HOME': 'home', 'USERPROFILE': 'profile'})
        command = codex_command('codex.exe', self.root, self.root / 'result.json')
        self.assertIn('workspace-write', command)
        self.assertIn('sandbox_workspace_write.network_access=false', command)
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', command)
        self.assertNotIn('--model', command)
        self.assertNotIn('-m', command)

    def test_output_validation_executes_decode_and_preserves_review_limits(self):
        root, qa, runner = self.valid_output()
        calls = []
        def wrapped(command, **kwargs):
            calls.append(command)
            return runner(command, **kwargs)
        paths, verification = validate_output(root, wrapped)
        self.assertEqual([command[0] for command in calls], ['ffprobe', 'ffmpeg'])
        self.assertIn('-xerror', calls[1])
        self.assertTrue(verification['decode_complete'])
        self.assertEqual(verification['perceptual_review']['listening'], 'pending')
        self.assertEqual(paths['reel.mp4'], root / 'output/reel.mp4')

    def test_changed_reel_is_rejected_before_probe(self):
        root, _, runner = self.valid_output()
        (root / 'output/reel.mp4').write_bytes(b'changed')
        with self.assertRaisesRegex(AppError, 'cambió'):
            validate_output(root, runner)

    def test_duplicate_image_aliases_do_not_satisfy_minimum(self):
        root, qa, runner = self.valid_output()
        qa['images'] = [qa['images'][0]] * 10
        write_json(root / 'output/QA.json', qa)
        with self.assertRaisesRegex(AppError, 'alias'):
            validate_output(root, runner)

    def test_missing_material_and_blocking_issues_do_not_deliver(self):
        root, qa, runner = self.valid_output()
        write_json(root / 'result.json', {'status': 'needs_material', 'summary': 'No voice'})
        with self.assertRaisesRegex(AppError, 'necesita material'):
            validate_output(root, runner)
        write_json(root / 'result.json', {'status': 'ready', 'summary': 'Fixture'})
        qa['blocking_issues'] = ['known cut defect']
        write_json(root / 'output/QA.json', qa)
        with self.assertRaisesRegex(AppError, 'defectos bloqueantes'):
            validate_output(root, runner)

    def test_decode_failure_does_not_pass(self):
        root, _, runner = self.valid_output()
        def failing(command, **kwargs):
            return runner(command, **kwargs) if command[0] == 'ffprobe' else subprocess.CompletedProcess(command, 1, '', 'corrupt')
        with self.assertRaisesRegex(AppError, 'decodificación'):
            validate_output(root, failing)

    def test_prepare_workspace_copies_only_requested_client_and_sources(self):
        project = self.root / 'project'
        for relative in SOURCE_FILES:
            path = project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{}', encoding='utf-8')
        music = project / MUSIC_PATH
        music.parent.mkdir(parents=True)
        music.write_bytes(b'music')
        write_json(project / 'config/video-style.json', {'music': {'source_sha256': file_digest(music)}})
        material = project / 'runtime/portal/job123/material'
        material.mkdir(parents=True)
        source = material / 'audio.wav'
        source.write_bytes(b'client voice')
        (project / 'runtime/portal.private.json').write_text('sensitive credential')
        (project / '.env').write_text('private')
        other = project / 'content/material/other-private.mp4'
        other.write_bytes(b'unrelated recording')
        snapshot = {'job': {'id': 'job123', 'title': 'Test', 'brief': 'Client data', 'references': []}, 'local_files': [str(source)]}
        reference = project / 'runtime/portal/job123/references/pin.jpg'
        reference.parent.mkdir()
        reference.write_bytes(b'reference-only-image')
        snapshot['local_reference_images'] = [{'path': str(reference), 'source_url': 'https://pin.it/example', 'note': 'Luz cálida'}]
        workspace = project / 'runtime/portal/workspaces/job123'
        result = prepare_workspace(project, snapshot, workspace, 'run123')
        self.assertEqual((workspace / 'material/audio.wav').read_bytes(), b'client voice')
        self.assertTrue((workspace / MUSIC_PATH).is_file())
        self.assertFalse((workspace / '.env').exists())
        self.assertFalse((workspace / 'runtime/portal.private.json').exists())
        self.assertFalse((workspace / 'content/material/other-private.mp4').exists())
        self.assertTrue(result['input_fingerprint'])
        self.assertEqual(result['reference_images'][0]['role'], 'reference_only')
        self.assertEqual((workspace / 'references/pin.jpg').read_bytes(), b'reference-only-image')
        with self.assertRaisesRegex(AppError, 'Ya existe'):
            prepare_workspace(project, snapshot, workspace, 'run123')

    def fake_portal(self, claim_error=False):
        calls = []
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root), list=lambda: [])
        def call(path, body):
            calls.append((path, body))
            if claim_error:
                raise OSError('lost response')
            return {'job': {'id': 'job123', 'state': 'producing', 'run_id': body['runId']}}
        portal.call = call
        return portal, calls

    def test_lost_claim_is_durable_and_never_retried(self):
        portal, calls = self.fake_portal(claim_error=True)
        worker = Worker(portal=portal)
        job = {'id': 'job123', 'state': 'received', 'revision': 1}
        with patch('marketing.portal_worker.find_codex', return_value='codex.exe'):
            with self.assertRaisesRegex(AppError, 'incierto'):
                worker.process_one(job)
            self.assertEqual(worker.process_one(job)['state'], 'skipped')
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(worker.receipt_path('job123').read_text())['state'], 'claim_unknown')

    def test_delivered_job_is_never_claimed(self):
        portal, calls = self.fake_portal()
        worker = Worker(portal=portal)
        self.assertEqual(worker.process_one({'id': 'job123', 'state': 'delivered'})['state'], 'skipped')
        self.assertEqual(calls, [])

    def test_status_rejects_reused_pid(self):
        write_json(self.root / 'runtime/portal/worker.json', {'pid': 123, 'process_identity': 'original', 'state': 'idle'})
        with patch('marketing.portal_worker.process_probe', return_value=(True, 'different')):
            status = read_status(self.root)
        self.assertFalse(status['running'])
        self.assertEqual(status['state'], 'interrupted')

    def test_successful_run_delivers_once_and_lost_delivery_response_is_reconciled(self):
        for lost in (False, True):
            with self.subTest(lost=lost):
                project = self.root / ('lost' if lost else 'normal')
                project.mkdir()
                calls = []
                state = {'id': 'job123', 'state': 'received', 'revision': 1}
                portal = types.SimpleNamespace(config=types.SimpleNamespace(root=project))
                def call(path, body):
                    calls.append(path)
                    state.update(state='producing', run_id=body['runId'])
                    return {'job': dict(state)}
                portal.call = call
                portal.get = lambda job: {'job': dict(state)}
                snapshot_path = project / 'snapshot.json'
                write_json(snapshot_path, {'job': state})
                portal.pull = lambda job: {'snapshot': str(snapshot_path)}
                def send_script(job, path):
                    calls.append('script')
                    state['state'] = 'script_approved'
                    return {'script_revision': 1}
                def send_reel(job, path, version):
                    calls.append('reel')
                    state['state'] = 'delivered'
                    if lost:
                        raise OSError('response lost')
                    return {'state': 'delivered', 'asset_id': 'asset123'}
                portal.script, portal.reel = send_script, send_reel
                worker = Worker(portal=portal, executor=lambda *args: calls.append('execute'),
                                validator=lambda workspace: ({'guion.txt': workspace / 'output/guion.txt', 'reel.mp4': workspace / 'output/reel.mp4'}, {'video_sha256': 'hash'}))
                with patch('marketing.portal_worker.find_codex', return_value='codex.exe'), \
                     patch('marketing.portal_worker.prepare_workspace'), \
                     patch('marketing.portal_worker.activity', return_value=__import__('contextlib').nullcontext()), \
                     patch.object(worker, 'save_status'):
                    result = worker.process_one(dict(state))
                    worker.process_one({'id': 'job123', 'state': 'received', 'revision': 1})
                self.assertEqual(result['state'], 'delivered')
                self.assertEqual(calls.count('execute'), 1)
                self.assertEqual(calls.count('reel'), 1)
                receipt = json.loads(worker.receipt_path('job123').read_text())
                self.assertEqual(receipt['state'], 'delivered')
                if lost:
                    self.assertTrue(receipt['reconciled'])


if __name__ == '__main__':
    unittest.main()
