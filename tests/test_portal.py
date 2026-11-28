import io
import json
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from marketing.config import AppError
from marketing.portal import NoRedirect, Portal, validate_id
from marketing.portal_references import allowed, collect
from marketing.store import file_digest


class PortalTests(unittest.TestCase):
    def test_reviewed_video_and_cover_travel_together_with_numeric_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            output = folder / 'workspace/output'
            output.mkdir(parents=True)
            video = output / 'reel.mp4'
            video.write_bytes(b'unit-test video; not actual media')
            cover = output / 'portada.png'
            cover.write_bytes(b'unit-test cover; not actual media')
            sha, cover_sha = file_digest(video), file_digest(cover)
            gate = {'gate_version': 1, 'passed': True, 'video_sha256': sha, 'visual_review': 'performed',
                    'listening_review': 'performed', 'thumbnail_review': 'performed', 'thumbnail_sha256': cover_sha,
                    'video_duration_seconds': 45, 'audio_duration_seconds': 45, 'references_checked': True,
                    'scene_count': 1, 'review_sha256': 'b' * 64}
            verification = {'video_sha256': sha, 'delivery_review': gate,
                            'audio_review': {'passed': True, 'export_sha256': sha, 'report_sha256': 'c' * 64}}
            metadata = {'format': {'duration': '45.000000'}, 'streams': [
                {'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920,
                 'avg_frame_rate': '30/1', 'duration': '45.000000'},
                {'codec_type': 'audio', 'codec_name': 'aac', 'duration': 'N/A', 'duration_ts': 2160000, 'time_base': '1/48000'}]}
            portal = object.__new__(Portal)
            portal.root = folder / 'receipts'
            job = {'id': 'job', 'revision': 3, 'state': 'script_approved', 'approved_script_revision': 1, 'script_revision': 1}
            assets, contents, staged = [], {}, []
            def call(route, body):
                if route.endswith('/files'):
                    ident = body['kind']
                    assets.append({'id': ident, 'state': 'ready'})
                    contents[ident] = b''
                    return {'id': ident, 'chunkSize': 10}
                if route.endswith('/complete'): return {'state': 'ready'}
                if route.endswith('/stage-reel'):
                    staged.append(body)
                    job.update(state='delivered', reel_id=body['assetId'])
                    return {'job': dict(job)}
                self.fail(route)
            def request(route, **kwargs):
                ident = route.split('/')[2]
                if '/parts/' in route:
                    contents[ident] += kwargs['raw']
                    return io.BytesIO(b'{}')
                return io.BytesIO(contents[ident])
            portal.get = lambda _: {'job': dict(job), 'files': assets}
            portal.call, portal.request = call, request
            def run(command, **kwargs):
                return subprocess.CompletedProcess(command, 0, json.dumps(metadata) if command[0] == 'ffprobe' else '', '')
            with patch('marketing.portal.subprocess.run', side_effect=run):
                result = portal.reel('job', video, 1, verification=verification)
                second = portal.reel('job', video, 1, verification=verification)
            self.assertEqual(result['state'], 'delivered')
            self.assertTrue(second['unchanged'])
            self.assertEqual(len(staged), 1)
            self.assertEqual(staged[0]['thumbnailId'], 'thumbnail')
            self.assertEqual(staged[0]['thumbnailSha256'], cover_sha)
            self.assertEqual(contents['thumbnail'], cover.read_bytes())
            self.assertEqual(contents['reel'], video.read_bytes())
            self.assertIsInstance(staged[0]['quality']['streams'][0]['duration'], float)
            cover.write_bytes(b'changed cover')
            with patch.object(portal, 'call') as mutation, self.assertRaisesRegex(AppError, 'portada exacta'):
                portal.reel('job', video, 1, verification=verification)
            mutation.assert_not_called()

    def test_pinterest_references_never_fetch_other_hosts_or_credentials(self):
        for url in ('https://localhost/x','https://pinterest.com.evil.test/x','https://u:p@pinterest.com/x','http://pin.it/x'):
            self.assertFalse(allowed(url))
        self.assertTrue(allowed('https://pin.it/abc'))
        self.assertTrue(allowed('https://i.pinimg.com/a.jpg', image=True))

    def test_public_thumbnail_is_reference_only_and_caches_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            references=[{'url':'https://pin.it/example','note':'Colores'}]
            calls=[]
            def fetch(url, limit):
                calls.append(url)
                return b'<meta property="og:image" content="https://i.pinimg.com/example.jpg">' if len(calls)==1 else b'\xff\xd8\xfftest'
            images,notes=collect(references,tmp,fetch)
            self.assertEqual(len(images),1)
            self.assertFalse(notes)
            self.assertEqual(len(calls),2)
            collect(references,tmp,lambda *_:self.fail('Cached reference fetched again'))
            manifests=list(Path(tmp).glob('*.json'))
            self.assertTrue(any(json.loads(p.read_text()).get('reference_only') for p in manifests if p.name!='references-status.json'))

    def test_config_disallows_credentials_and_path_and_plaintext_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'private.json'
            for url in ('http://example.com', 'https://user:password@example.com', 'https://example.com/path', 'https://example.com?token=oops'):
                config.write_text(json.dumps({'base_url': url, 'token': 'a' * 40}))
                with self.assertRaises(AppError):
                    Portal(config, Path(tmp))

    def test_remote_identifiers_cannot_escape_workspace(self):
        for value in ('../file', 'C:\\file', '/tmp/file', '', 123):
            with self.assertRaises(AppError):
                validate_id(value)

    def test_redirect_never_forwards_service_token(self):
        with self.assertRaises(AppError):
            NoRedirect().redirect_request(None, None, 302, None, {}, 'https://another.example.com')

    def test_source_download_enforces_size_and_ignores_filename_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            config=folder/'private.json'
            config.write_text(json.dumps({'base_url':'https://example.com','token':'a'*40}))
            portal=Portal(config,folder)
            asset={'id':'safe-id','name':'../../private.wav','size':3,'etag':'test'}
            with patch.object(portal,'request',return_value=io.BytesIO(b'abcd')):
                with self.assertRaises(AppError):portal.download(asset,folder)
            self.assertFalse((folder/'safe-id.wav').exists())
            with patch.object(portal,'request',return_value=io.BytesIO(b'abc')):
                result=Path(portal.download(asset,folder))
            self.assertEqual(result,folder/'safe-id.wav')
            self.assertEqual(result.read_bytes(),b'abc')

    def test_unchanged_script_is_resent_when_retry_needs_server_transition(self):
        text = 'Este guion conserva exactamente el texto de la locución autorizada.'
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'guion.txt'
            script.write_text(text + '\n', encoding='utf-8')
            portal = object.__new__(Portal)
            for state, approved_revision in [('producing', 3), ('received', 3), ('script_approved', 2)]:
                with self.subTest(state=state, approved_revision=approved_revision):
                    job = {'id': 'job-test', 'state': state, 'script': text, 'revision': 7,
                           'script_revision': 3, 'approved_script_revision': approved_revision}
                    saved = {**job, 'state': 'script_approved', 'script_revision': 4,
                             'approved_script_revision': 4, 'revision': 8}
                    with patch.object(portal, 'get', return_value={'job': job}), \
                            patch.object(portal, 'call', return_value={'job': saved}) as call:
                        result = portal.script('job-test', script)
                    call.assert_called_once_with('/jobs/job-test/script', {'revision': 7, 'script': text})
                    self.assertEqual(result, {'id': 'job-test', 'state': 'script_approved', 'script_revision': 4})

    def test_unchanged_approved_script_stays_idempotent_including_delivered_job(self):
        text = 'Este guion aprobado no necesita una nueva revisión ni otra entrega.'
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / 'guion.txt'
            script.write_text(text, encoding='utf-8')
            portal = object.__new__(Portal)
            for state in ('script_approved', 'reel_review', 'reel_changes', 'delivered'):
                with self.subTest(state=state):
                    job = {'id': 'job-test', 'state': state, 'script': text, 'revision': 7,
                           'script_revision': 3, 'approved_script_revision': 3}
                    with patch.object(portal, 'get', return_value={'job': job}), \
                            patch.object(portal, 'call') as call:
                        result = portal.script('job-test', script)
                    call.assert_not_called()
                    self.assertEqual(result, {'id': 'job-test', 'state': state, 'script_revision': 3, 'unchanged': True})


if __name__=='__main__':unittest.main()
