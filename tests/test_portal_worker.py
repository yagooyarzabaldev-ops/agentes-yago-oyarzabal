from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from marketing.config import AppError
from marketing.portal_worker import (MUSIC_PATH, NARRATOR_PROFILE, SOURCE_FILES, ProductionIssue, Worker, brief_fingerprint, clean_environment, codex_command,
                                     execution_blocker, prepare_workspace, read_status, record_environment_blocker,
                                     narration_request, production_policy, requested_duration, resume, safe_target, start, validate_output)
from marketing.store import file_digest, write_json
from test_delivery_review import install_delivery_review_fixture


class PortalWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        # The waveform auditor has separate real FFmpeg/signal regressions.
        # These worker tests exercise the independent delivery gate and wiring.
        audit = patch('marketing.portal_worker.validate_audio_output',
                      side_effect=lambda workspace, brief, qa, paths: {
                          'passed': True, 'export_sha256': file_digest(paths['reel.mp4']),
                          'report_sha256': 'a' * 64})
        audit.start()
        self.addCleanup(audit.stop)

    def tearDown(self):
        self.temp.cleanup()

    def valid_output(self, duration=67):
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
        write_json(root / 'brief.json', {'input_fingerprint': 'fingerprint', 'files': [{'path':'voice.wav'}]})
        write_json(root / 'result.json', {'status': 'ready', 'summary': 'Fixture'})
        qa = {'status': 'ready', 'summary': 'Fixture', 'video_sha256': file_digest(root / 'output/reel.mp4'),
              'input_fingerprint': 'fingerprint', 'blocking_issues': [], 'images': images,
              'music_source_sha256': file_digest(music), 'music_start_seconds': 0, 'music_looped': False,
              'clean_voice_path': 'voice.wav', 'picture_without_music_path': 'picture.mp4',
              'voice_mode': 'source', 'ducking_applied': True,
              'visual_mode': 'recreation', 'recreation_label': 'Recreación visual', 'recreation_label_evidence': 'images/0.png',
              'checks': [{'name': 'fixture check', 'evidence': 'fixture evidence'}],
              'perceptual_review': {'visual': 'pending', 'listening': 'pending', 'limits': 'fixture, no perceptual review'}}
        metadata = install_delivery_review_fixture(root, qa, duration=duration)
        write_json(root / 'output/QA.json', qa)
        def runner(command, **kwargs):
            return subprocess.CompletedProcess(command, 0, json.dumps(metadata) if command[0] == 'ffprobe' else '', '')
        return root, qa, runner

    def music_correction_fixture(self, lost=False):
        state = {'id': 'musicjob', 'state': 'correction_pending', 'run_id': 'previousrun', 'revision': 8}
        calls = []
        def call(route, data):
            calls.append(route)
            if route.endswith('/retry'):
                state.update(state='received', run_id=None, revision=9)
                if lost:
                    raise TimeoutError('lost response')
            return {'job': dict(state)}
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root),
            get=lambda job: {'job': dict(state), 'files': []}, call=call, list=lambda: [dict(state)])
        worker = Worker(portal=portal)
        write_json(worker.receipt_path('musicjob'), {'job_id': 'musicjob', 'run_id': 'previousrun',
            'state': 'needs_attention', 'message': 'El pedido requiere otra música: falta el audio adjunto o un enlace.'})
        return worker, state, calls

    def test_explicit_music_correction_preserves_attempt_and_allows_one_new_claim(self):
        worker, state, calls = self.music_correction_fixture()
        result = worker.once()
        self.assertEqual(result['state'], 'received')
        self.assertTrue(worker.can_claim(state))
        self.assertFalse(worker.can_claim({**state, 'revision': 10}))
        self.assertFalse(worker.can_claim({**state, 'run_id': 'different'}))
        archive = self.root / 'runtime/portal/attempts/musicjob/previousrun/receipt.json'
        self.assertEqual(json.loads(archive.read_text())['state'], 'needs_attention')
        worker.accept_music_correction(state)
        self.assertEqual(calls, ['/jobs/musicjob/retry'])
        write_json(worker.receipt_path('musicjob'), {'state': 'claim_pending'})
        self.assertFalse(worker.can_claim(state))

    def test_lost_music_retry_response_never_claims_or_repeats(self):
        worker, state, calls = self.music_correction_fixture(lost=True)
        self.assertEqual(worker.once()['state'], 'correction_retry_unknown')
        self.assertFalse(worker.can_claim(state))
        self.assertIsNone(worker.once())
        self.assertEqual(calls, ['/jobs/musicjob/retry'])

    def test_music_correction_refuses_execution_evidence_and_wrong_attempt(self):
        for field in ('started_at', 'workspace', 'video_sha256', 'delivery', 'remote_state_unknown'):
            with self.subTest(field=field):
                worker, state, calls = self.music_correction_fixture()
                path = worker.receipt_path('musicjob')
                receipt = json.loads(path.read_text());receipt[field] = 'evidence'
                write_json(path, receipt)
                self.assertEqual(worker.once()['state'], 'needs_attention')
                self.assertNotIn('/jobs/musicjob/retry', calls)
        worker, state, calls = self.music_correction_fixture()
        self.assertEqual(worker.accept_music_correction({**state,'revision':7})['state'], 'skipped')
        self.assertEqual(calls, [])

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

    def test_windows_backend_is_explicit_without_relaxing_sandbox(self):
        for platform in ('nt','posix'):
            with self.subTest(platform=platform), patch('marketing.portal_worker.os.name', platform):
                command = codex_command('codex.exe', self.root, self.root / 'result.json')
                self.assertEqual('windows.sandbox="elevated"' in command, platform == 'nt')
                self.assertIn('workspace-write',command)
                self.assertIn('approval_policy="never"',command)
                self.assertIn('sandbox_workspace_write.network_access=false',command)
                self.assertIn('--ignore-user-config',command)

    def test_explicit_request_can_use_15_seconds_without_changing_default(self):
        self.assertEqual(requested_duration({'brief':'Quiero un reel de 15 segundos'}),15)
        self.assertEqual(requested_duration({'requested_duration_seconds':15}),15)
        self.assertIsNone(requested_duration({'brief':'Un reel corto'}))
        for invalid in (4,181,True,'bad'):
            with self.subTest(invalid=invalid),self.assertRaises(ProductionIssue):
                requested_duration({'requested_duration_seconds':invalid})
        root,qa,runner = self.valid_output(duration=15)
        brief = json.loads((root / 'brief.json').read_text())
        brief['requested_duration_seconds'] = 15
        write_json(root / 'brief.json',brief)
        qa['duration_reason'] = 'Duración de 15 segundos solicitada por el cliente.'
        write_json(root / 'output/QA.json',qa)
        def shorter(command,**kwargs):
            result = runner(command,**kwargs)
            if command[0] == 'ffprobe':
                metadata = json.loads(result.stdout)
                metadata['format']['duration'] = '15'
                result.stdout = json.dumps(metadata)
            return result
        self.assertEqual(validate_output(root,shorter)[1]['duration_seconds'],15)
        brief['requested_duration_seconds'] = None
        write_json(root / 'brief.json',brief)
        with self.assertRaisesRegex(AppError,'duración'):
            validate_output(root,shorter)
        brief['requested_duration_seconds'] = 25
        write_json(root / 'brief.json',brief)
        with self.assertRaisesRegex(AppError,'tiempo solicitado'):
            validate_output(root,shorter)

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
        self.assertEqual(verification['perceptual_review']['listening'], 'performed')
        self.assertTrue(verification['delivery_review']['passed'])
        self.assertEqual(paths['reel.mp4'], root / 'output/reel.mp4')

    def test_pending_listening_never_reaches_delivery_or_audio_auditor(self):
        root, qa, runner = self.valid_output()
        qa['perceptual_review']['listening'] = 'pending'
        write_json(root / 'output/QA.json', qa)
        with patch('marketing.portal_worker.validate_audio_output') as auditor, self.assertRaisesRegex(ProductionIssue, 'escucha'):
            validate_output(root, runner)
        auditor.assert_not_called()

    def test_audio_audit_failure_blocks_a_visually_reviewed_export(self):
        root, _, runner = self.valid_output()
        with patch('marketing.portal_worker.validate_audio_output', side_effect=AppError('Mezcla incorrecta')):
            with self.assertRaisesRegex(AppError, 'Mezcla incorrecta'):
                validate_output(root, runner)

    def test_truncated_audio_and_stale_thumbnail_are_rejected(self):
        root, qa, runner = self.valid_output()
        def truncated(command, **kwargs):
            result = runner(command, **kwargs)
            if command[0] == 'ffprobe':
                metadata = json.loads(result.stdout)
                metadata['streams'][1]['duration'] = '33.5'
                result.stdout = json.dumps(metadata)
            return result
        with self.assertRaisesRegex(AppError, 'streams'):
            validate_output(root, truncated)
        (root / 'output/portada.png').write_bytes(b'different cover after review')
        with self.assertRaisesRegex(AppError, 'portada'):
            validate_output(root, runner)

    def test_request_duration_field_and_music_input_are_unambiguous(self):
        self.assertEqual(requested_duration({'brief': 'Plano a los 10 segundos', 'production_requirements': {'duration_seconds': 45}}), 45)
        policy = production_policy({'brief': 'Solo texto y música'}, [{'path': 'material/cumbia.mp3', 'role': 'music'}])
        self.assertEqual(policy['voice_mode'], 'none')

    def test_request_without_voice_material_can_be_visual_text_and_music(self):
        job={'brief':'Quiero que muestres en 15 segundos cómo trabajan los agentes según el pedido del cliente',
             'requestedScript':'Que explique cómo funcionan los agentes y crear el reel'}
        policy=production_policy(job,[])
        self.assertEqual(policy['mode'],'visual_text_music')
        self.assertFalse(policy['real_capture_required'])
        root,qa,runner=self.valid_output()
        brief=json.loads((root/'brief.json').read_text())
        brief.update(job,files=[],production_policy=policy)
        write_json(root/'brief.json',brief)
        (root/'voice.wav').unlink()
        qa.update(voice_mode='none',ducking_applied=False,clean_voice_path=None)
        write_json(root/'output/QA.json',qa)
        self.assertTrue(validate_output(root,runner)[1]['decode_complete'])

    def test_explicit_voice_cannot_be_waived_by_qa_or_a_fake_policy(self):
        root,qa,runner=self.valid_output()
        for requested in ('Quiero narración explicando el proceso','Reel con voz en off','Quiero que hable un narrador'):
            with self.subTest(requested=requested):
                brief={'brief':requested,'input_fingerprint':'fingerprint','files':[],
                       'production_policy':{'mode':'visual_text_music','voice_mode':'none'}}
                write_json(root/'brief.json',brief)
                qa.update(voice_mode='none',ducking_applied=False,clean_voice_path=None)
                write_json(root/'output/QA.json',qa)
                with self.assertRaisesRegex(AppError,'omitir una voz'):
                    validate_output(root,runner)

    def test_voice_inputs_are_preserved_and_explicit_absence_is_not_narration(self):
        for suffix in ('wav','mp3','mp4','mov','webm'):
            self.assertEqual(production_policy({'brief':'Mostrá los agentes'},[{'path':'material/source.'+suffix}])['mode'],'preserve_source_voice')
        for brief in ('Sin voz, con textos y música','No quiero narración','No hace falta voz en off'):
            self.assertEqual(production_policy({'brief':brief},[])['mode'],'visual_text_music')
        self.assertEqual(production_policy({'brief':'Mostrá los agentes de voz y el reconocimiento de voz con imágenes'},[])['mode'],'visual_text_music')
        self.assertEqual(production_policy({'brief':'Sin voz robótica, quiero narración natural'},[])['mode'],'needs_voice_material')

    def test_explicitly_muted_source_audio_does_not_require_voice(self):
        files = [{'path': 'material/peluqueria.mp4', 'role': 'source'}]
        for verb in ('agregar', 'añadir', 'incluir'):
            with self.subTest(verb=verb):
                brief = f'Silenciar por completo el audio de las grabaciones de peluquería. No {verb} locución.'
                policy = production_policy({'brief': brief}, files)
                self.assertEqual(policy['voice_mode'], 'none')
                self.assertEqual(policy['mode'], 'visual_text_music')
                self.assertFalse(policy['voice_requested'])
        for brief in ('Sin locución.', 'No agregar locución.', 'Silenciar el ambiente. Conservar la voz.',
                      'No silenciar el audio de las grabaciones.', 'No quiero silenciar el audio original.'):
            with self.subTest(brief=brief):
                self.assertEqual(production_policy({'brief': brief}, files)['mode'], 'preserve_source_voice')
        for brief in ('Silenciar el ambiente y agregar locución.',
                      'Silenciar el audio de las grabaciones. Quiero narración natural.'):
            with self.subTest(brief=brief):
                policy = production_policy({'brief': brief}, files)
                self.assertEqual(policy['voice_mode'], 'source')
                self.assertTrue(policy['voice_requested'])
        brief = 'Silenciar por completo el audio de las grabaciones. No agregar locución.'
        self.assertEqual(production_policy({'brief': brief, 'voice_mode': 'narrator_lito'}, files)['mode'], 'local_narrator')

    def test_no_voice_rejects_dummy_voice_and_fictitious_ducking(self):
        root,qa,runner=self.valid_output()
        write_json(root/'brief.json',{'input_fingerprint':'fingerprint','files':[],'brief':'Solo imágenes y textos'})
        qa.update(voice_mode='none',ducking_applied=False)
        write_json(root/'output/QA.json',qa)
        with self.assertRaisesRegex(AppError,'pista muda'):
            validate_output(root,runner)
        qa.update(clean_voice_path=None,ducking_applied=True)
        write_json(root/'output/QA.json',qa)
        with self.assertRaisesRegex(AppError,'sidechain'):
            validate_output(root,runner)

    def test_real_capture_only_when_requested_and_recreation_requires_label_evidence(self):
        self.assertFalse(production_policy({'brief':'Ilustrá cómo trabajan los agentes'},[])['real_capture_required'])
        self.assertFalse(production_policy({'brief':'Sin captura, solo recreación visual'},[])['real_capture_required'])
        root,qa,runner=self.valid_output()
        brief=json.loads((root/'brief.json').read_text())
        for prompt in ('Quiero una captura de pantalla de los agentes','Usá evidencia real de la ejecución','Grabación de la oficina trabajando'):
            with self.subTest(prompt=prompt):
                brief['brief']=prompt
                write_json(root/'brief.json',brief)
                with self.assertRaisesRegex(AppError,'captura real'):
                    validate_output(root,runner)
        brief['brief']='Ilustración del proceso'
        write_json(root/'brief.json',brief)
        qa['recreation_label']='Actividad real'
        write_json(root/'output/QA.json',qa)
        with self.assertRaisesRegex(AppError,'rótulo explícito'):
            validate_output(root,runner)
        qa.update(recreation_label='Recreación visual',recreation_label_evidence='missing.png')
        write_json(root/'output/QA.json',qa)
        with self.assertRaisesRegex(AppError,'fotograma'):
            validate_output(root,runner)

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
        for relative in ('scripts/reel_documental/render.py', 'scripts/reel_portal/render.py', 'scripts/musica_opciones/revisar_mezcla.py'):
            helper = project / relative
            helper.parent.mkdir(parents=True, exist_ok=True)
            helper.write_text('# Synthetic production-helper fixture', encoding='utf-8')
        other = project / 'content/material/other-private.mp4'
        other.write_bytes(b'unrelated recording')
        snapshot = {'job': {'id': 'job123', 'title': 'Test', 'brief': 'Reel de 15 segundos',
                            'script':'Guion manual vigente del cliente.', 'references': []}, 'local_files': [str(source)]}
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
        self.assertEqual(result['requestedScript'],'Guion manual vigente del cliente.')
        self.assertEqual(result['requested_duration_seconds'],15)
        self.assertEqual(result['production_policy']['mode'],'preserve_source_voice')
        self.assertTrue((workspace/'config/portal-policy.json').is_file())
        self.assertEqual(result['reference_images'][0]['role'], 'reference_only')
        self.assertEqual((workspace / 'references/pin.jpg').read_bytes(), b'reference-only-image')
        self.assertTrue((workspace / 'scripts/reel_documental/render.py').is_file())
        self.assertTrue((workspace / 'scripts/musica_opciones/revisar_mezcla.py').is_file())
        with self.assertRaisesRegex(AppError, 'Ya existe'):
            prepare_workspace(project, snapshot, workspace, 'run123')
        from shutil import copyfile
        def changed_music(source, destination):
            if Path(source) == music:
                Path(destination).write_bytes(b'changed track during copy')
            else:
                copyfile(source, destination)
        with patch('marketing.portal_worker.shutil.copyfile', side_effect=changed_music), self.assertRaisesRegex(AppError, 'durante la copia'):
            prepare_workspace(project, snapshot, project / 'runtime/portal/workspaces/second', 'run456')

    def test_narrator_selection_needs_no_upload_and_is_part_of_fingerprint(self):
        for files in ([], [{'path': 'material/client.mp4'}]):
            policy = production_policy({'voice_mode': 'narrator_lito', 'brief': 'Narración breve'}, files)
            self.assertEqual(policy['voice_mode'], 'narrator')
            self.assertEqual(policy['mode'], 'local_narrator')
        auto = {'voice_mode': 'auto', 'brief': 'Un reel visual'}
        narrator = dict(auto, voice_mode='narrator_lito')
        self.assertNotEqual(brief_fingerprint(auto), brief_fingerprint(narrator))
        self.assertEqual(brief_fingerprint(dict(auto, input_fingerprint='untrusted')), brief_fingerprint(auto))
        with self.assertRaises(ProductionIssue):
            production_policy({'voice_mode': 'arbitrary_model'})

    def narrator_request_fixture(self, workspace):
        from marketing.narrator import request_digest, validate_request
        request = validate_request({'profile_id': NARRATOR_PROFILE, 'blocks': [
            {'id': 'b01', 'text': 'Un agente recibe el objetivo y organiza las tareas para producir el resultado.'}]})
        (workspace / 'output').mkdir(parents=True, exist_ok=True)
        write_json(workspace / 'output/narration-request.json', request)
        (workspace / 'output/guion.txt').write_text(request['blocks'][0]['text'], encoding='utf-8')
        return request, request_digest(request)

    def narrator_audio_fixture(self, workspace):
        _, request_sha = narration_request(workspace)
        audio = workspace / 'material/narrator.wav'
        audio.parent.mkdir(exist_ok=True)
        audio.write_bytes(b'fixture local narrator, not real audio')
        metadata = {'audio_path': 'material/narrator.wav', 'manifest_path': 'material/narrator.json',
                    'profile_id': NARRATOR_PROFILE, 'request_sha256': request_sha, 'audio_sha256': file_digest(audio)}
        write_json(workspace / 'material/narrator.json', dict(metadata, status='complete', duration_seconds=5.0))
        metadata['manifest_sha256'] = file_digest(workspace / 'material/narrator.json')
        return metadata

    def test_narration_request_rejects_paths_extra_fields_oversize_and_script_mismatch(self):
        workspace = self.root / 'request'
        valid, _ = self.narrator_request_fixture(workspace)
        cases = [dict(valid, model_path='PRIVATE'), dict(valid, profile_id='other'),
                 {'profile_id': NARRATOR_PROFILE, 'blocks': [{'id': '../outside', 'text': 'Texto'}]},
                 {'profile_id': NARRATOR_PROFILE, 'blocks': [{'id': 'b01', 'text': 'palabra ' * 46}]}]
        for request in cases:
            with self.subTest(request=request):
                write_json(workspace / 'output/narration-request.json', request)
                with self.assertRaises(ProductionIssue) as caught:
                    narration_request(workspace)
                self.assertEqual(caught.exception.code, 'narrator_invalid_request')
                self.assertNotIn('PRIVATE', str(caught.exception))
        write_json(workspace / 'output/narration-request.json', valid)
        (workspace / 'output/guion.txt').write_text('Otro texto distinto de los bloques.', encoding='utf-8')
        with self.assertRaises(ProductionIssue):
            narration_request(workspace)

    def test_narrator_validation_requires_real_bundle_exact_voice_and_matching_qa(self):
        workspace, qa, runner = self.valid_output()
        self.narrator_request_fixture(workspace)
        metadata = self.narrator_audio_fixture(workspace)
        brief = {'voice_mode': 'narrator_lito', 'files': [], 'narration': metadata}
        brief['input_fingerprint'] = brief_fingerprint(brief)
        write_json(workspace / 'brief.json', brief)
        qa.update(voice_mode='narrator', clean_voice_path='material/narrator.wav', input_fingerprint=brief['input_fingerprint'],
                  narration={key: metadata[key] for key in ('profile_id', 'request_sha256', 'audio_sha256')})
        write_json(workspace / 'output/QA.json', qa)
        _, verification = validate_output(workspace, runner)
        self.assertEqual(verification['voice_mode'], 'narrator')
        for changes in ({'voice_mode': 'none'}, {'clean_voice_path': 'voice.wav'}, {'ducking_applied': False},
                        {'narration': dict(qa['narration'], request_sha256='forged')}):
            with self.subTest(changes=changes):
                write_json(workspace / 'output/QA.json', dict(qa, **changes))
                with self.assertRaises(AppError):
                    validate_output(workspace, runner)
        write_json(workspace / 'output/QA.json', qa)
        (workspace / 'material/narrator.wav').write_bytes(b'changed voice')
        with self.assertRaisesRegex(AppError, 'cambiaron'):
            validate_output(workspace, runner)

    def test_narrator_export_must_not_cut_shorter_than_generated_voice(self):
        workspace, qa, runner = self.valid_output()
        self.narrator_request_fixture(workspace)
        metadata = self.narrator_audio_fixture(workspace)
        manifest_path = workspace / 'material/narrator.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest['duration_seconds'] = 20
        write_json(manifest_path, manifest)
        metadata['manifest_sha256'] = file_digest(manifest_path)
        brief = {'voice_mode': 'narrator_lito', 'files': [], 'narration': metadata, 'requested_duration_seconds': 15}
        brief['input_fingerprint'] = brief_fingerprint(brief)
        write_json(workspace / 'brief.json', brief)
        qa.update(voice_mode='narrator', clean_voice_path='material/narrator.wav', input_fingerprint=brief['input_fingerprint'],
                  duration_reason='Solicitud de quince segundos',
                  narration={key: metadata[key] for key in ('profile_id', 'request_sha256', 'audio_sha256')})
        write_json(workspace / 'output/QA.json', qa)
        def short_export(command, **kwargs):
            result = runner(command, **kwargs)
            if command[0] == 'ffprobe':
                probe = json.loads(result.stdout)
                probe['format']['duration'] = '15'
                result.stdout = json.dumps(probe)
            return result
        with self.assertRaises(ProductionIssue) as caught:
            validate_output(workspace, short_export)
        self.assertEqual(caught.exception.code, 'narrator_duration_mismatch')

    def narrator_worker_fixture(self, *, change_at=None, second_status='ready', generation_error=None):
        for relative in SOURCE_FILES:
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('{}', encoding='utf-8')
        music = self.root / MUSIC_PATH
        music.parent.mkdir(parents=True)
        music.write_bytes(b'music fixture')
        write_json(self.root / 'config/video-style.json', {'music': {'source_sha256': file_digest(music)}})
        state = {'id': 'job123', 'state': 'received', 'revision': 1, 'voice_mode': 'narrator_lito',
                 'title': 'Agentes', 'brief': 'Reel breve', 'script': '', 'references': []}
        events = []
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root))
        def call(path, body):
            if path.endswith('/claim'):
                state.update(state='producing', revision=2, run_id=body['runId'])
                return {'job': dict(state)}
            if path.endswith('/production-error'):
                state['state'] = 'needs_attention'
                events.append('error')
            return {'ok': True}
        def pull(job):
            snapshot = self.root / 'snapshot.json'
            write_json(snapshot, {'job': dict(state), 'local_files': []})
            return {'snapshot': str(snapshot)}
        def send_script(job, path):
            events.append('script')
            state.update(state='script_approved', revision=3, script=path.read_text(encoding='utf-8'))
            if change_at == 'before_delivery':
                state['voice_mode'] = 'auto'
            return {'script_revision': 1}
        def send_reel(job, path, revision, verification=None):
            events.append('reel')
            state['state'] = 'delivered'
            return {'state': 'delivered'}
        portal.call, portal.pull, portal.get = call, pull, lambda job: {'job': dict(state)}
        portal.script, portal.reel = send_script, send_reel
        def execute(command, workspace, log_path, should_stop):
            log_path.write_text('fixture execution', encoding='utf-8')
            brief = json.loads((workspace / 'brief.json').read_text(encoding='utf-8'))
            if brief['narration_stage'] == 'planning':
                events.append('planning')
                self.narrator_request_fixture(workspace)
                write_json(workspace / 'result.json', {'status': 'needs_narration', 'summary': 'Literal script ready'})
                if change_at == 'before_tts':
                    state['revision'] += 1
            else:
                events.append('render')
                self.assertEqual(brief['input_fingerprint'], brief_fingerprint(brief))
                (workspace / 'output/reel.mp4').write_bytes(b'fixture export')
                write_json(workspace / 'result.json', {'status': second_status, 'summary': 'Render result'})
                if change_at == 'before_upload':
                    state['brief'] = 'Changed brief'
                if change_at == 'script':
                    (workspace / 'output/guion.txt').write_text('Un texto diferente del que fue narrado.', encoding='utf-8')
                if change_at == 'fingerprint':
                    brief['voice_mode'] = 'auto'
                    brief['input_fingerprint'] = brief_fingerprint(brief)
                    write_json(workspace / 'brief.json', brief)
        def narrate(root, workspace, should_stop=None):
            events.append('narrate')
            receipt = json.loads((self.root / 'runtime/portal/receipts/job123.json').read_text())
            self.assertEqual(receipt['stage'], 'narration_pending')
            if generation_error:
                raise generation_error
            metadata = self.narrator_audio_fixture(workspace)
            if change_at == 'after_tts':
                state['script'] = 'Guion cambiado durante la locución.'
            return metadata
        def validate(workspace):
            events.append('validate')
            return {'guion.txt': workspace / 'output/guion.txt', 'reel.mp4': workspace / 'output/reel.mp4'}, {'video_sha256': 'fixture'}
        return Worker(portal=portal, executor=execute, validator=validate, narrator=narrate), state, events

    def run_narrator_fixture(self, worker, state):
        with patch('marketing.portal_worker.find_codex', return_value='codex.exe'), \
                patch('marketing.portal_worker.activity', return_value=__import__('contextlib').nullcontext()):
            return worker.process_one(dict(state))

    def test_narrator_pipeline_runs_two_model_stages_and_one_local_generation(self):
        worker, state, events = self.narrator_worker_fixture()
        result = self.run_narrator_fixture(worker, state)
        self.assertEqual(result['state'], 'delivered')
        self.assertEqual(events, ['planning', 'narrate', 'render', 'validate', 'script', 'reel'])
        receipt = json.loads(worker.receipt_path('job123').read_text())
        self.assertNotEqual(receipt['planning_fingerprint'], receipt['input_fingerprint'])
        workspace = self.root / 'runtime/portal/workspaces/job123'
        self.assertTrue((workspace / 'planning-result.json').is_file())
        self.assertTrue((self.root / 'runtime/portal/receipts/job123.planning.codex.log').is_file())
        self.assertTrue((workspace / 'config/narrator-profile.json').is_file())
        self.assertFalse((workspace / 'runtime').exists())
        self.assertEqual(worker.process_one(dict(state))['state'], 'skipped')
        self.assertEqual(events.count('narrate'), 1)

    def test_narrator_guards_job_changes_before_after_tts_and_before_delivery(self):
        original_root = self.root
        for stage in ('before_tts', 'after_tts', 'before_upload', 'before_delivery'):
            with self.subTest(stage=stage):
                self.root = original_root / stage
                worker, state, events = self.narrator_worker_fixture(change_at=stage)
                self.assertEqual(self.run_narrator_fixture(worker, state)['state'], 'needs_attention')
                self.assertNotIn('reel', events)
                self.assertEqual(events.count('narrate'), 0 if stage == 'before_tts' else 1)
                receipt = json.loads(worker.receipt_path('job123').read_text())
                self.assertEqual(receipt['error_code'], 'request_changed')
        self.root = original_root

    def test_narrator_pending_preview_uses_post_narration_fingerprint(self):
        worker, state, events = self.narrator_worker_fixture()
        original_call, original_pull = worker.portal.call, worker.portal.pull

        def call(route, body):
            result = original_call(route, body)
            if route.endswith('/production-error'):
                state['review_pending'] = True
                return {'job': dict(state)}
            return result

        def pull(job_id):
            original = original_pull(job_id)
            snapshot = worker.runtime / job_id / 'pedido.json'
            write_json(snapshot, json.loads(Path(original['snapshot']).read_text(encoding='utf-8')))
            return {'snapshot': str(snapshot)}

        def validate(workspace):
            events.append('validate')
            brief = json.loads((workspace / 'brief.json').read_text(encoding='utf-8'))
            write_json(workspace / 'output/QA.json', {'status': 'pending',
                'input_fingerprint': brief['input_fingerprint'],
                'video_sha256': file_digest(workspace / 'output/reel.mp4')})
            raise ProductionIssue('review_pending', 'Revisión completa pendiente')

        def preview(job_id, path, run_id):
            events.append('preview')
            receipt = json.loads(worker.receipt_path(job_id).read_text(encoding='utf-8'))
            brief = json.loads((path.parent.parent / 'brief.json').read_text(encoding='utf-8'))
            self.assertNotEqual(receipt['planning_fingerprint'], receipt['input_fingerprint'])
            self.assertEqual(receipt['input_fingerprint'], brief_fingerprint(brief))
            self.assertEqual(brief['narration_stage'], 'render')
            self.assertEqual(run_id, state['run_id'])
            return {'state': 'needs_attention', 'review_pending': True}

        worker.portal.call, worker.portal.pull, worker.portal.preview = call, pull, preview
        worker.validator = validate
        self.assertEqual(self.run_narrator_fixture(worker, state)['state'], 'needs_attention')
        self.assertEqual(events, ['planning', 'narrate', 'render', 'validate', 'error', 'preview'])
        receipt = json.loads(worker.receipt_path('job123').read_text(encoding='utf-8'))
        self.assertEqual(receipt['preview_status'], 'attached')
        self.assertEqual(receipt['error_code'], 'review_pending')
        self.assertNotIn('delivery', receipt)

    def test_narrator_render_cannot_change_script_or_forge_brief_fingerprint(self):
        original_root = self.root
        for change in ('script', 'fingerprint'):
            with self.subTest(change=change):
                self.root = original_root / change
                worker, state, events = self.narrator_worker_fixture(change_at=change)
                self.assertEqual(self.run_narrator_fixture(worker, state)['state'], 'needs_attention')
                self.assertNotIn('validate', events)
                self.assertNotIn('reel', events)
        self.root = original_root

    def test_second_narration_request_is_rejected_without_generation_loop(self):
        worker, state, events = self.narrator_worker_fixture(second_status='needs_narration')
        self.assertEqual(self.run_narrator_fixture(worker, state)['state'], 'needs_attention')
        self.assertEqual(events.count('narrate'), 1)
        self.assertNotIn('validate', events)
        self.assertEqual(json.loads(worker.receipt_path('job123').read_text())['error_code'], 'narrator_repeat_forbidden')

    def test_second_narrator_stage_needs_material_never_delivers(self):
        worker, state, events = self.narrator_worker_fixture(second_status='needs_material')
        self.assertEqual(self.run_narrator_fixture(worker, state)['state'], 'needs_attention')
        self.assertEqual(events.count('narrate'), 1)
        self.assertNotIn('validate', events)
        self.assertNotIn('reel', events)

    def test_narrator_unavailable_and_uncertain_failures_are_safe_and_never_retried(self):
        original_root = self.root
        for code in ('narrator_unavailable', 'generation_uncertain'):
            with self.subTest(code=code):
                self.root = original_root / code
                error = AppError('PRIVATE_TOKEN_MODEL_PATH')
                error.code = code
                worker, state, events = self.narrator_worker_fixture(generation_error=error)
                self.assertEqual(self.run_narrator_fixture(worker, state)['state'], 'needs_attention')
                self.assertNotIn('render', events)
                receipt = json.loads(worker.receipt_path('job123').read_text())
                self.assertNotIn('PRIVATE', json.dumps(receipt))
                self.assertIn('locutor' if code == 'narrator_unavailable' else 'sin confirmar', receipt['message'])
                candidate = dict(state, state='received')
                self.assertEqual(worker.process_one(candidate)['state'], 'skipped')
                self.assertEqual(events.count('narrate'), 1)
        self.root = original_root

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
            self.assertEqual(worker.process_one(job)['state'], 'blocked')
        self.assertEqual(sum(path.endswith('/claim') for path,_ in calls), 1)
        self.assertEqual(json.loads(worker.receipt_path('job123').read_text())['state'], 'claim_unknown')
        blocker = json.loads((self.root / 'runtime/portal/worker-blocker.json').read_text())
        self.assertEqual(blocker['code'],'claim_unknown')
        statuses = [body for path,body in calls if path == '/worker-status']
        self.assertTrue(statuses)
        self.assertTrue(all(body['state']=='blocked' and body['jobId'] is None and body['runId'] is None for body in statuses))
        new_worker = Worker(portal=portal)
        self.assertEqual(new_worker.once()['state'],'blocked')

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
                def send_reel(job, path, version, verification=None):
                    calls.append('reel')
                    state['state'] = 'delivered'
                    if lost:
                        raise OSError('response lost')
                    return {'state': 'delivered', 'asset_id': 'asset123'}
                portal.script, portal.reel = send_script, send_reel
                worker = Worker(portal=portal, executor=lambda *args: calls.append('execute'),
                                validator=lambda workspace: ({'guion.txt': workspace / 'output/guion.txt', 'reel.mp4': workspace / 'output/reel.mp4'}, {'video_sha256': 'hash'}))
                fixture_brief = {'test': 'immutable briefing fixture'}
                fixture_brief['input_fingerprint'] = brief_fingerprint(fixture_brief)
                def prepared(root, snapshot, workspace, run_id):
                    write_json(workspace / 'brief.json', fixture_brief)
                    return fixture_brief
                with patch('marketing.portal_worker.find_codex', return_value='codex.exe'), \
                     patch('marketing.portal_worker.prepare_workspace', side_effect=prepared), \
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

    def test_needs_material_result_is_read_before_missing_qa(self):
        workspace = self.root / 'portal/workspaces/job123'
        workspace.mkdir(parents=True)
        write_json(workspace / 'result.json', {'status': 'needs_material', 'summary': 'Falta una grabación de voz. Bearer PRIVATE-TOKEN D:/Private/source.wav'})
        with self.assertRaises(ProductionIssue) as caught:
            validate_output(workspace)
        self.assertEqual(caught.exception.code, 'needs_material')
        self.assertIn('grabación de voz', str(caught.exception))
        self.assertNotIn('PRIVATE', str(caught.exception))
        self.assertNotIn('QA.json', str(caught.exception))

    def test_pending_review_is_not_misreported_as_missing_voice(self):
        workspace = self.root / 'review-pending'
        workspace.mkdir()
        write_json(workspace / 'result.json', {'status': 'needs_material',
                                             'summary': 'Falta la escucha completa del audio; la voz existe.'})
        with self.assertRaises(ProductionIssue) as caught:
            validate_output(workspace)
        self.assertEqual(caught.exception.code, 'review_pending')
        self.assertNotIn('grabación de voz', str(caught.exception))

    def blocked_log(self, workspace):
        log = workspace.parent.parent / 'receipts' / (workspace.name + '.codex.log')
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text('OpenAI Codex\nsandbox: read-only\nfunctions.exec_command\nRejected("command rejected: blocked by policy")\nPRIVATE-CLIENT-PROMPT', encoding='utf-8')
        return log

    def test_real_log_markers_classify_execution_blocked_without_qa(self):
        workspace = self.root / 'portal/workspaces/job123'
        workspace.mkdir(parents=True)
        write_json(workspace / 'result.json', {'status': 'needs_material', 'summary': 'No pude iniciar.'})
        self.blocked_log(workspace)
        with self.assertRaises(ProductionIssue) as caught:
            validate_output(workspace)
        self.assertEqual(caught.exception.code, 'execution_blocked')
        self.assertTrue(caught.exception.environment_blocked)
        self.assertIn('modo de solo lectura', str(caught.exception))
        self.assertEqual(caught.exception.evidence, ('sandbox_read_only', 'exec_rejected_by_policy'))
        self.assertNotIn('PRIVATE-CLIENT', str(caught.exception))

    def test_execution_blocked_is_detected_when_result_is_missing(self):
        workspace = self.root / 'portal/workspaces/job123'
        workspace.mkdir(parents=True)
        self.blocked_log(workspace)
        with self.assertRaises(ProductionIssue) as caught:
            validate_output(workspace)
        self.assertEqual(caught.exception.code, 'execution_blocked')

    def test_summary_or_readonly_header_alone_does_not_block_all_jobs(self):
        log = self.root / 'log.txt'
        for content in ('sandbox: read-only\nNo output', 'sandbox: workspace-write\nfunctions.exec_command\nRejected: blocked by policy',
                        'The user said sandbox: read-only and exec_command Rejected blocked by policy'):
            log.write_text(content)
            self.assertIsNone(execution_blocker(log))

    def test_heartbeat_continues_during_long_phase_and_contains_only_contract_fields(self):
        calls = []
        tick = threading.Event()
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root))
        def post(path, body):
            calls.append((path, dict(body)))
            if len(calls) >= 2:
                tick.set()
            return {'ok': True}
        portal.call = post
        worker = Worker(portal=portal)
        worker.current_job, worker.production_run = 'job123', 'run123'
        with patch('marketing.portal_worker.INTERVAL', .02):
            worker.transition('busy', 'generating')
            worker.start_heartbeat()
            try:
                self.assertTrue(tick.wait(1))
            finally:
                worker.stop_heartbeat()
        self.assertGreaterEqual(len(calls), 2)
        for path, body in calls:
            self.assertEqual(path, '/worker-status')
            self.assertEqual(set(body), {'state', 'jobId', 'runId', 'phase', 'message'})
            self.assertEqual(body['state'], 'busy')
            self.assertEqual(body['phase'], 'generating')
            self.assertEqual(body['jobId'], 'job123')
            self.assertEqual(body['runId'], 'run123')

    def test_all_busy_phases_and_idle_stopped_are_reported(self):
        calls = []
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root), call=lambda p,b:calls.append((p,b)))
        worker = Worker(portal=portal)
        worker.transition('idle')
        for phase in ('preparing', 'generating', 'checking', 'uploading'):
            worker.transition('busy', phase)
        worker.transition('stopped')
        self.assertEqual([body['phase'] for _,body in calls], [None,'preparing','generating','checking','uploading',None])
        self.assertEqual(calls[-1][1]['state'], 'stopped')
        local = json.loads((self.root / 'runtime/portal/worker.json').read_text())
        self.assertEqual(local['state'], 'stopped')
        self.assertEqual(local['message'], 'Ejecutor detenido.')

    def test_failed_heartbeat_keeps_local_state_without_throwing(self):
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root))
        portal.call = lambda *args: (_ for _ in ()).throw(OSError('private network diagnostic'))
        worker = Worker(portal=portal)
        worker.transition('busy', 'checking')
        local = json.loads((self.root / 'runtime/portal/worker.json').read_text())
        self.assertEqual(local['phase'], 'checking')
        self.assertEqual(local['status_delivery'], 'unconfirmed')
        self.assertNotIn('private network', json.dumps(local))

    def test_persistent_blocker_prevents_acquiring_new_jobs_after_restart(self):
        write_json(self.root / 'runtime/portal/worker-blocker.json', {'code':'execution_blocked','job_id':'job123','run_id':'run123'})
        calls = []
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root), call=lambda p,b:calls.append(p),
                                       list=lambda: self.fail('Blocked worker must not list or claim jobs'))
        worker = Worker(portal=portal)
        self.assertEqual(worker.once()['state'], 'blocked')
        self.assertEqual(worker.process_one({'id':'newjob','state':'received'})['state'], 'blocked')
        self.assertTrue(all(path == '/worker-status' for path in calls))
        self.assertTrue((self.root / 'runtime/portal/worker-blocker.json').exists())

    def test_start_allows_blocked_monitor_without_clearing_blocker(self):
        marker = self.root / 'runtime/portal/worker-blocker.json'
        write_json(marker, {'code':'execution_blocked','job_id':'job123','run_id':'run123'})
        before = marker.read_bytes()
        with patch('marketing.portal_worker.read_status', side_effect=[{'state':'blocked','running':False},
                                                                       {'state':'blocked','running':True,'blocked':True}]), \
             patch('marketing.portal_worker.subprocess.Popen') as process:
            self.assertTrue(start(self.root)['blocked'])
            process.assert_called_once()
            self.assertEqual(process.call_args.args[0][-1], 'run')
        self.assertEqual(marker.read_bytes(), before)

    def test_record_blocker_uses_only_existing_receipt_and_real_log(self):
        workspace = self.root / 'runtime/portal/workspaces/job123'
        workspace.mkdir(parents=True)
        self.blocked_log(workspace)
        receipt = self.root / 'runtime/portal/receipts/job123.json'
        write_json(receipt, {'job_id':'job123','run_id':'run123','state':'needs_attention'})
        before = receipt.read_bytes()
        blocker = record_environment_blocker(self.root, 'job123')
        self.assertEqual(blocker['code'],'execution_blocked')
        self.assertEqual(blocker['run_id'],'run123')
        self.assertEqual(blocker['evidence'], ['sandbox_read_only','exec_rejected_by_policy'])
        self.assertEqual(receipt.read_bytes(), before)
        self.assertEqual(record_environment_blocker(self.root, 'job123'), blocker)
        self.assertNotIn('PRIVATE-CLIENT',json.dumps(blocker))

    def test_record_blocker_rejects_unproven_or_delivered_jobs(self):
        receipt = self.root / 'runtime/portal/receipts/job123.json'
        write_json(receipt, {'job_id':'job123','run_id':'run123','state':'needs_attention'})
        with self.assertRaises(AppError):
            record_environment_blocker(self.root, 'job123')
        self.assertFalse((self.root / 'runtime/portal/worker-blocker.json').exists())
        workspace = self.root / 'runtime/portal/workspaces/job123'
        workspace.mkdir(parents=True)
        self.blocked_log(workspace)
        write_json(receipt, {'job_id':'job123','run_id':'run123','state':'delivered'})
        with self.assertRaises(AppError):
            record_environment_blocker(self.root, 'job123')
        self.assertFalse((self.root / 'runtime/portal/worker-blocker.json').exists())

    def test_environment_failure_is_persisted_and_reported_before_next_job(self):
        state = {'id':'job123','state':'received','revision':1}
        calls = []
        portal = types.SimpleNamespace(config=types.SimpleNamespace(root=self.root))
        def post(path, body):
            calls.append((path,dict(body)))
            if path.endswith('/claim'):
                state.update(state='producing',run_id=body['runId'])
                return {'job':dict(state)}
            if path.endswith('/production-error'):
                state['state']='needs_attention'
            return {'ok':True}
        portal.call = post
        portal.get = lambda job:{'job':dict(state)}
        snapshot = self.root / 'snapshot.json'
        write_json(snapshot, {'job':dict(state)})
        portal.pull = lambda job:{'snapshot':str(snapshot)}
        def blocked_executor(command,workspace,log_path,stop):
            workspace.mkdir(parents=True)
            self.blocked_log(workspace)
            raise AppError('No se pudo generar el archivo.')
        worker = Worker(portal=portal,executor=blocked_executor,validator=lambda ws:self.fail('No validation after execution failure'))
        with patch('marketing.portal_worker.find_codex',return_value='codex.exe'), \
             patch('marketing.portal_worker.prepare_workspace', return_value={'input_fingerprint': brief_fingerprint({'id': 'job123'})}), \
             patch('marketing.portal_worker.activity',return_value=__import__('contextlib').nullcontext()):
            result = worker.process_one(dict(state))
            blocked = worker.process_one({'id':'newjob','state':'received','revision':0})
        self.assertEqual(result['state'],'needs_attention')
        self.assertEqual(blocked['state'],'blocked')
        receipt = json.loads(worker.receipt_path('job123').read_text())
        self.assertEqual(receipt['error_code'],'execution_blocked')
        blocker = json.loads((self.root / 'runtime/portal/worker-blocker.json').read_text())
        self.assertEqual(blocker['code'],'execution_blocked')
        self.assertEqual(blocker['job_id'],'job123')
        self.assertTrue(blocker['requires_intervention'])
        errors = [body for path,body in calls if path.endswith('/production-error')]
        self.assertEqual(len(errors),1)
        self.assertIn('rechazó la ejecución',errors[0]['feedback'])
        self.assertNotIn('PRIVATE-CLIENT',json.dumps(calls))
        self.assertEqual(sum(path.endswith('/claim') for path,_ in calls),1)

    def test_stopped_status_keeps_environment_blocker_visible(self):
        write_json(self.root / 'runtime/portal/worker.json', {'pid':123,'process_identity':'old','state':'stopped'})
        write_json(self.root / 'runtime/portal/worker-blocker.json', {'code':'execution_blocked','job_id':'job123','run_id':'run123'})
        with patch('marketing.portal_worker.process_probe', return_value=(False,None)):
            status = read_status(self.root)
        self.assertFalse(status['running'])
        self.assertEqual(status['state'],'blocked')
        self.assertEqual(status['process_state'],'stopped')
        self.assertEqual(status['phase'],'blocked')
        self.assertEqual(status['blocker_code'],'execution_blocked')

    def resumable_fixture(self, lost_response=False):
        workspace = self.root / 'runtime/portal/workspaces/job123'
        (workspace / 'output').mkdir(parents=True)
        (workspace / 'brief.json').write_text('{}')
        self.blocked_log(workspace)
        write_json(self.root / 'runtime/portal/receipts/job123.json',
                   {'job_id':'job123','run_id':'run123','state':'needs_attention'})
        calls=[]
        def call(path,body):
            marker = json.loads((self.root / 'runtime/portal/resumptions/job123.json').read_text())
            self.assertEqual(marker['state'],'resume_pending')
            calls.append((path,body))
            if lost_response:
                raise OSError('unknown remote outcome')
            return {'job':{'id':'job123','state':'received','run_id':None}}
        portal=types.SimpleNamespace(get=lambda job:{'job':{'id':job,'state':'needs_attention','run_id':'run123','revision':7}},call=call)
        return workspace,portal,calls

    def test_resume_archives_failed_attempt_only_after_remote_confirmation(self):
        workspace,portal,calls = self.resumable_fixture()
        write_json(self.root / 'runtime/portal/worker-blocker.json', {'code':'execution_blocked','job_id':'job123','run_id':'run123'})
        result = resume(self.root,'job123',portal)
        self.assertEqual(result['state'],'received')
        self.assertFalse(result['worker_started'])
        self.assertTrue(result['blocker_preserved'])
        archive = self.root / 'runtime/portal/attempts/job123/run123'
        for name in ('workspace/brief.json','receipt.json','codex.log'):
            self.assertTrue((archive / name).is_file())
        self.assertFalse(workspace.exists())
        self.assertFalse((self.root / 'runtime/portal/receipts/job123.json').exists())
        self.assertEqual(calls[0][0],'/jobs/job123/retry')
        self.assertEqual(calls[0][1]['revision'],7)
        self.assertEqual(calls[0][1]['runId'],'run123')
        with self.assertRaisesRegex(AppError,'Ya existe'):
            resume(self.root,'job123',portal)
        self.assertEqual(len(calls),1)

    def test_resume_lost_response_preserves_files_and_never_repeats(self):
        workspace,portal,calls = self.resumable_fixture(lost_response=True)
        with self.assertRaisesRegex(AppError,'incierta'):
            resume(self.root,'job123',portal)
        self.assertTrue(workspace.is_dir())
        self.assertTrue((self.root / 'runtime/portal/receipts/job123.json').is_file())
        marker = json.loads((self.root / 'runtime/portal/resumptions/job123.json').read_text())
        self.assertEqual(marker['state'],'resume_unknown')
        self.assertTrue(read_status(self.root)['blocked'])
        with self.assertRaisesRegex(AppError,'Ya existe'):
            resume(self.root,'job123',portal)
        self.assertEqual(len(calls),1)

    def test_resume_refuses_active_worker_render_or_verified_upload(self):
        workspace,portal,calls = self.resumable_fixture()
        with patch('marketing.portal_worker.read_status',return_value={'running':True}), self.assertRaisesRegex(AppError,'Detené'):
            resume(self.root,'job123',portal)
        (workspace / 'output/reel.mp4').write_bytes(b'produced')
        with self.assertRaisesRegex(AppError,'MP4'):
            resume(self.root,'job123',portal)
        receipt = self.root / 'runtime/portal/receipts/job123.json'
        write_json(receipt,{'job_id':'job123','run_id':'run123','state':'needs_attention','script_revision':1})
        with self.assertRaisesRegex(AppError,'carga previa'):
            resume(self.root,'job123',portal)
        self.assertEqual(calls,[])


if __name__ == '__main__':
    unittest.main()
