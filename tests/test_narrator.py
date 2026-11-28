from __future__ import annotations

import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from marketing import narrator as n
from marketing.store import file_digest, write_json


class NarratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'runtime/workspaces/client'
        (self.workspace / 'output').mkdir(parents=True)
        self.request = {'profile_id': n.PROFILE_ID, 'blocks': [{'id': 'opening', 'text': 'Tu idea toma forma.'},
                                                            {'id': 'ending', 'text': 'La convertimos en un reel.'}]}
        write_json(self.workspace / 'output/narration-request.json', self.request)
        trusted = self.root / 'trusted'
        trusted.mkdir()
        (trusted / 'cpu_runtime.py').write_text('# fixture only, never imported')
        (trusted / 'reference.wav').write_bytes(b'private anchor fixture')
        (trusted / 'origin.wav').write_bytes(b'private origin fixture')
        model = trusted / 'model'
        model.mkdir()
        (model / 'weights.gguf').write_bytes(b'fixture weights, never loaded')
        profile = json.loads((Path(n.__file__).parents[1] / 'config/narrator-profile.json').read_text(encoding='utf-8'))
        profile['reference_sha256'] = file_digest(trusted / 'reference.wav')
        profile['reference_source_sha256'] = file_digest(trusted / 'origin.wav')
        write_json(trusted / 'reference.json', {'sha256': profile['reference_sha256'], 'text': profile['reference_text'],
                                               'source': str(trusted / 'origin.wav'), 'source_sha256': profile['reference_source_sha256']})
        write_json(trusted / 'model.json', {'model': profile['model'], 'revision': profile['model_revision'],
                   'files': [{'rfilename': 'weights.gguf', 'size': (model / 'weights.gguf').stat().st_size,
                              'lfs': {'sha256': file_digest(model / 'weights.gguf')}}]})
        profile.update(cpu_runtime_sha256=file_digest(trusted / 'cpu_runtime.py'),
                       model_manifest_sha256=file_digest(trusted / 'model.json'),
                       reference_manifest_sha256=file_digest(trusted / 'reference.json'))
        write_json(self.root / 'config/narrator-profile.json', profile)
        self.private = {'schema_version': 1, 'enabled': True, 'profile_id': n.PROFILE_ID,
                        'python_executable': sys.executable, 'cpu_runtime': str(trusted / 'cpu_runtime.py'),
                        'model_dir': str(model), 'model_manifest': str(trusted / 'model.json'),
                        'reference_audio': str(trusted / 'reference.wav'), 'reference_manifest': str(trusted / 'reference.json')}
        write_json(self.root / 'runtime/narrator.private.json', self.private)

    def tearDown(self):
        self.temp.cleanup()

    def wav(self, path, data=None):
        path.parent.mkdir(parents=True, exist_ok=True)
        data = data if data is not None else b''.join(struct.pack('<h', round(3000 * math.sin(i * .08))) for i in range(4800))
        with wave.open(str(path), 'wb') as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(24000)
            out.writeframes(data)
        return data

    def fake_child(self, root, attempt, paths, should_stop):
        request = n._read(attempt / 'request.json')
        contract = n._read(attempt / 'contract.json')
        rows, data = [], b''
        for index, block in enumerate(request['blocks']):
            path = attempt / 'blocks' / (block['id'] + '.wav')
            samples = self.wav(path)
            rows.append({**block, 'frames': len(samples) // 2, 'audio_sha256': file_digest(path),
                         'code_count': 10, 'generation_seconds': .01})
            data += samples
            if index < len(request['blocks']) - 1:
                data += b'\0\0' * round(contract['block_gap_seconds'] * 24000)
        self.wav(attempt / 'narrator.wav', data)
        write_json(attempt / 'generated.json', {'status': 'complete', 'request_sha256': n.request_digest(request),
                   'contract_sha256': n._digest(contract), 'audio_sha256': file_digest(attempt / 'narrator.wav'), 'blocks': rows})

    def test_validation_normalizes_only_whitespace_and_preserves_block_order(self):
        request = {'profile_id': n.PROFILE_ID, 'blocks': [{'id': 'a', 'text': '  Hola,\n mundo.\t'}]}
        normalized = n.validate_request(request)
        self.assertEqual(normalized['blocks'][0]['text'], 'Hola, mundo.')
        self.assertEqual(n.request_digest(request), n.request_digest(normalized))
        self.assertNotEqual(n.request_digest(self.request), n.request_digest({**self.request, 'blocks': list(reversed(self.request['blocks']))}))

    def test_rejects_path_command_profile_duplicates_and_limit_overflows(self):
        bad = [None, {'profile_id': 'other', 'blocks': []},
               {**self.request, 'command': 'run remote'},
               {**self.request, 'blocks': [{'id': '../path', 'text': 'Texto'}]},
               {**self.request, 'blocks': [{'id': 'x', 'text': 'Texto', 'file': 'secret'}]},
               {**self.request, 'blocks': [self.request['blocks'][0]] * 2},
               {**self.request, 'blocks': [{'id': 'x', 'text': 'word ' * 46}]},
               {**self.request, 'blocks': [{'id': str(i), 'text': 'word ' * 44} for i in range(7)]},
               {**self.request, 'blocks': [{'id': 'x', 'text': 'x' * 6001}]},
               {**self.request, 'blocks': [{'id': 'x', 'text': 'hello\x00world'}]}]
        for request in bad:
            with self.subTest(request=request), self.assertRaises(n.NarratorError) as error:
                n.validate_request(request)
            self.assertEqual(error.exception.code, 'invalid_request')

    def test_preflight_checks_sources_without_runtime_import_or_private_paths(self):
        with patch('marketing.narrator.importlib.util.spec_from_file_location') as loader:
            result = n.preflight(self.root)
            loader.assert_not_called()
        self.assertTrue(result['available'])
        self.assertEqual(result['cpu_threads'], 2)
        self.assertNotIn(str(self.root), json.dumps(result))
        (self.root / 'trusted/model/weights.gguf').write_bytes(b'changed model')
        with self.assertRaises(n.NarratorError) as error:
            n.preflight(self.root)
        self.assertEqual(error.exception.code, 'narrator_unavailable')

    def test_complete_generation_timings_and_exact_reuse(self):
        with patch('marketing.narrator._run_child', side_effect=self.fake_child) as child:
            first = n.generate_narration(self.root, self.workspace)
            second = n.generate_narration(self.root, self.workspace)
        child.assert_called_once()
        self.assertFalse(first['reused'])
        self.assertTrue(second['reused'])
        self.assertEqual(first['audio_sha256'], second['audio_sha256'])
        manifest = n._read(self.workspace / first['manifest_path'])
        self.assertEqual(manifest['status'], 'complete')
        self.assertEqual(manifest['duration_seconds'], .6)
        self.assertEqual(manifest['blocks'][1]['start_seconds'], .4)
        self.assertEqual(manifest['review']['listening'], 'pending')
        self.assertFalse(manifest['reused_prior_narration_pcm'])
        self.assertEqual(first['manifest_sha256'], file_digest(self.workspace / first['manifest_path']))

    def test_changed_request_does_not_reuse_or_regenerate(self):
        with patch('marketing.narrator._run_child', side_effect=self.fake_child) as child:
            n.generate_narration(self.root, self.workspace)
            self.request['blocks'][0]['text'] = 'Otra idea.'
            write_json(self.workspace / 'output/narration-request.json', self.request)
            with self.assertRaises(n.NarratorError) as error:
                n.generate_narration(self.root, self.workspace)
        self.assertEqual(error.exception.code, 'generation_uncertain')
        child.assert_called_once()

    def test_failed_attempt_is_durable_and_never_retried(self):
        with patch('marketing.narrator._run_child', side_effect=OSError('private diagnostic')) as child:
            with self.assertRaises(n.NarratorError) as error:
                n.generate_narration(self.root, self.workspace)
            self.assertNotIn('private diagnostic', str(error.exception))
            with self.assertRaises(n.NarratorError) as repeated:
                n.generate_narration(self.root, self.workspace)
        self.assertEqual(repeated.exception.code, 'generation_uncertain')
        child.assert_called_once()
        self.assertFalse((self.workspace / 'material/narrator.wav').exists())

    def test_orphan_or_tampered_output_never_overwritten(self):
        with patch('marketing.narrator._run_child', side_effect=self.fake_child) as child:
            self.wav(self.workspace / 'material/narrator.wav')
            before = file_digest(self.workspace / 'material/narrator.wav')
            with self.assertRaises(n.NarratorError) as error:
                n.generate_narration(self.root, self.workspace)
            child.assert_not_called()
        self.assertEqual(error.exception.code, 'generation_uncertain')
        self.assertEqual(file_digest(self.workspace / 'material/narrator.wav'), before)

    def test_complete_receipt_rejects_changed_manifest(self):
        with patch('marketing.narrator._run_child', side_effect=self.fake_child):
            n.generate_narration(self.root, self.workspace)
        path = self.workspace / 'material/narrator.json'
        value = n._read(path)
        value['review']['listening'] = 'invented'
        write_json(path, value)
        with patch('marketing.narrator._run_child') as child, self.assertRaises(n.NarratorError) as error:
            n.generate_narration(self.root, self.workspace)
        child.assert_not_called()
        self.assertEqual(error.exception.code, 'output_invalid')

    def test_max_steps_truncation_prevents_publishing_audio(self):
        def capped(*args):
            self.fake_child(*args)
            path = args[1] / 'generated.json'
            result = n._read(path)
            result['blocks'][0]['code_count'] = 400
            write_json(path, result)
        with patch('marketing.narrator._run_child', side_effect=capped), self.assertRaises(n.NarratorError) as error:
            n.generate_narration(self.root, self.workspace)
        self.assertEqual(error.exception.code, 'output_invalid')
        self.assertFalse((self.workspace / 'material/narrator.wav').exists())

    def test_truncated_and_silent_wav_are_rejected(self):
        path = self.root / 'sample.wav'
        self.wav(path)
        path.write_bytes(path.read_bytes()[:-1])
        with self.assertRaises(n.NarratorError):
            n.inspect_wav(path)
        self.wav(path, b'\0\0' * 4800)
        with self.assertRaises(n.NarratorError):
            n.inspect_wav(path)

    def test_client_cannot_select_runtime_or_escape_workspace(self):
        with self.assertRaises(n.NarratorError):
            n.generate_narration(self.root, self.root.parent)
        self.private['reference_audio'] = str(self.workspace / 'output/narration-request.json')
        write_json(self.root / 'runtime/narrator.private.json', self.private)
        with patch('marketing.narrator._run_child') as child, self.assertRaises(n.NarratorError):
            n.generate_narration(self.root, self.workspace)
        child.assert_not_called()

    def test_prestart_cancellation_has_no_generation_attempt(self):
        with patch('marketing.narrator._run_child') as child, self.assertRaises(n.NarratorError) as error:
            n.generate_narration(self.root, self.workspace, should_stop=lambda: True)
        child.assert_not_called()
        self.assertEqual(error.exception.code, 'generation_cancelled')
        self.assertFalse((self.root / 'runtime/narrator-attempts').exists())

    def test_child_environment_and_network_guard(self):
        with patch.dict('os.environ', {'OPENAI_API_KEY': 'secret', 'PORTAL_SERVICE_TOKEN': 'private', 'PYTHONPATH': 'client'}, clear=False):
            env = n._child_environment()
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('PORTAL_SERVICE_TOKEN', env)
        self.assertNotIn('PYTHONPATH', env)
        self.assertEqual(env['HF_HUB_OFFLINE'], '1')
        self.assertEqual(env['OMP_NUM_THREADS'], '2')
        with self.assertRaises(n.NarratorError):
            n._offline_guard('socket.connect', ())

    def test_model_lock_prevents_parallel_generation(self):
        with n._lock(self.root / 'runtime/locks/narrator.lock'):
            with patch('marketing.narrator._run_child') as child, self.assertRaises(n.NarratorError) as error:
                n.generate_narration(self.root, self.workspace)
        child.assert_not_called()
        self.assertEqual(error.exception.code, 'narrator_busy')


if __name__ == '__main__':
    unittest.main()
