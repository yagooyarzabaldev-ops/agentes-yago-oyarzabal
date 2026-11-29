"""Offline contracts and synthetic FFmpeg fixtures; no Instagram/AI/social calls."""
from __future__ import annotations

import copy
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketing.config import AppError
from marketing.crm_portal import CrmPortal
from marketing.crm_production import (copy_reference, prepare_analysis, prepare_production,
                                       validate_image_output, validate_source_review)
from marketing.crm_worker import CrmWorker, publication_package, public_failure
from marketing.instagram_reference import (InstagramResolver, ReferenceError, canonical_url, gallery_media,
                                            inspect_media, media_url, prepare_inspection, ytdlp_media)
from marketing.portal_worker import SOURCE_FILES, brief_fingerprint
from marketing.store import digest, file_digest, write_json

REPO = Path(__file__).resolve().parents[1]
URL = 'https://www.instagram.com/p/FixtureAbc/'
CDN = 'https://scontent.example.cdninstagram.com/image.jpg?fixture=1'


def run_media(args):
    result = subprocess.run(['ffmpeg', '-hide_banner', '-v', 'error', '-y', *args], capture_output=True, timeout=30)
    if result.returncode:
        raise AssertionError(result.stderr.decode(errors='replace'))


def fixture_image(path, color='purple', size='1080x1350'):
    path.parent.mkdir(parents=True, exist_ok=True)
    run_media(['-f', 'lavfi', '-i', f'color={color}:s={size}', '-frames:v', '1', '-threads', '1', str(path)])
    return path


def fixture_asset_review(workspace, config=None, *, expected_input_fingerprint):
    """Synthetic reviewer double; the host receipt and MP4 hashes remain real."""
    report = {'version': 1, 'state': 'verified', 'approved': True,
              'video_sha256': file_digest(workspace / 'output/reel.mp4'),
              'input_fingerprint': expected_input_fingerprint, 'unique_originals': 10,
              'asset_ids': [f'fixture-original-{index}' for index in range(10)],
              'method': 'model_vision_source_comparison',
              'fixture': 'Synthetic mocked review, no model perception performed.'}
    receipt = workspace.parent / 'crm-asset-review/fixture/report.json'
    write_json(receipt, report)
    return {**report, 'receipt': str(receipt), 'receipt_sha256': file_digest(receipt)}


def fixture_source(directory, kind='image', audio=False):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / ('reference.jpg' if kind == 'image' else 'reference.mp4')
    if kind == 'image':
        fixture_image(path, 'blue', '320x240')
    else:
        args = ['-f', 'lavfi', '-i', 'testsrc2=s=320x240:r=10']
        if audio:
            args += ['-f', 'lavfi', '-i', 'sine=frequency=400:sample_rate=16000']
        run_media([*args, '-t', '2', '-c:v', 'libx264', '-threads', '1', '-pix_fmt', 'yuv420p',
                   *(['-c:a', 'aac'] if audio else ['-an']), str(path)])
    media = inspect_media(path, kind)
    frames, sound = prepare_inspection(path, directory, media)
    return dict(media, url=URL if kind == 'image' else URL.replace('/p/', '/reel/'), path=str(path),
                sha256=file_digest(path), frames=frames, audio=sound, caption='Synthetic test fixture', role='reference_only')


def fixture_review(workspace):
    source = json.loads((workspace / 'source.json').read_text())
    audio = {'status': 'not_present'}
    if source['hasAudio']:
        audio = {'status': 'performed', 'method': 'actual_listening', 'source_sha256': source['audio']['sha256'],
                 'segments': [{'start': 0, 'end': source['duration'], 'observation': 'Synthetic fixture declaration only; no real listening asserted.'}]}
    review = {'status': 'ready', 'source_sha256': source['sha256'], 'kind': source['kind'],
              'idea': 'Synthetic fixture idea for an offline contract test.',
              'adaptation': 'Synthetic adaptation declaration for an offline contract test.',
              'visual': {'status': 'performed', 'summary': 'Synthetic fixture review, not an actual editorial approval.',
                         'frames': [{'path': x['path'], 'sha256': x['sha256']} for x in source['frames']]}, 'audio': audio}
    write_json(workspace / 'source-review.json', review)
    write_json(workspace / 'result.json', {'status': 'ready', 'summary': 'Test double'})
    return review


def copy_contracts(root):
    for relative in SOURCE_FILES:
        source, target = REPO / relative, root / relative
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


class InstagramExtractionTests(unittest.TestCase):
    def test_canonical_link_strips_tracking_and_preserves_shortcode(self):
        self.assertEqual(canonical_url('https://instagram.com/reels/Ab_C-9/?igsh=tracking'), 'https://www.instagram.com/reel/Ab_C-9/')
        self.assertEqual(canonical_url('https://www.instagram.com/creator/p/Ab12/'), 'https://www.instagram.com/p/Ab12/')
        self.assertEqual(canonical_url('https://www.instagram.com/tv/Ab12/'), 'https://www.instagram.com/tv/Ab12/')

    def test_link_validation_blocks_noninstagram_credentials_local_urls(self):
        for url in ('http://instagram.com/p/A/', 'https://instagram.com.evil.test/p/A/', 'https://u:p@instagram.com/p/A/',
                    'https://127.0.0.1/p/A/', 'file:///tmp/source', 'https://instagram.com:444/p/A/',
                    'https://instagram.com/accounts/login/', 'https://instagram.com/share/accounts/unknown/'):
            with self.subTest(url=url), self.assertRaises(ReferenceError):
                canonical_url(url)

    def test_media_allowlist_rejects_ssrf_and_lookalike_suffixes(self):
        self.assertEqual(media_url(CDN, resolve=False), CDN)
        for url in ('https://127.0.0.1/image.jpg', 'https://cdninstagram.com.evil.test/a',
                    'https://scontent.cdninstagram.com@evil.test/a', 'https://scontent.cdninstagram.com:444/a', 'http://scontent.cdninstagram.com/a'):
            with self.subTest(url=url), self.assertRaises(ReferenceError):
                media_url(url, resolve=False)
        with patch('marketing.instagram_reference.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 443))]), self.assertRaises(ReferenceError):
            media_url(CDN)

    def test_gallery_returns_media_not_caption_or_preview(self):
        value = [[2, {'category': 'instagram'}], [3, CDN, {'extension': 'jpg', 'description': 'Fixture'}]]
        self.assertEqual(gallery_media(value)['kind'], 'image')
        self.assertEqual(gallery_media([[3, CDN.replace('.jpg', '.mp4'), {'extension': 'mp4'}]])['kind'], 'reel')
        carousel = gallery_media([[3, CDN, {'extension': 'jpg'}], [3, CDN.replace('image', 'second'), {'extension': 'jpg'}]])
        self.assertEqual(carousel['kind'], 'carousel')
        self.assertEqual(len(carousel['items']), 2)
        for invalid in ([[2, {'thumbnail': CDN}]], {'thumbnail': CDN}):
            with self.assertRaises(ReferenceError):
                gallery_media(invalid)

    def test_ytdlp_never_promotes_thumbnail_to_video_and_accepts_silent_video(self):
        with self.assertRaises(ReferenceError):
            ytdlp_media({'thumbnail': CDN, 'description': 'A reel'})
        result = ytdlp_media({'formats': [{'url': CDN.replace('.jpg', '.mp4'), 'ext': 'mp4', 'vcodec': 'h264', 'acodec': 'none'}]})
        self.assertEqual(result['kind'], 'reel')
        self.assertFalse(result['audio_expected'])
        complete = {'url': CDN.replace('.jpg', '-complete.mp4'), 'ext': 'mp4', 'vcodec': 'h264', 'acodec': 'aac', 'height': 720}
        silent = {'url': CDN.replace('.jpg', '-video-only.mp4'), 'ext': 'mp4', 'vcodec': 'h264', 'acodec': 'none', 'height': 1080}
        self.assertEqual(ytdlp_media({'formats': [silent, complete]})['url'], complete['url'])
        with self.assertRaises(ReferenceError):
            ytdlp_media({'formats': [silent, {'url': CDN, 'ext': 'm4a', 'vcodec': 'none', 'acodec': 'aac'}]})

    def test_missing_extractors_fail_without_prompting_or_downloading(self):
        with tempfile.TemporaryDirectory() as temp, patch('marketing.instagram_reference.find_extractor', return_value=None):
            with self.assertRaises(ReferenceError) as caught:
                InstagramResolver().resolve(URL, Path(temp))
            self.assertEqual(caught.exception.code, 'extractor_missing')
            self.assertEqual(caught.exception.public_message, 'No pude leer esta publicación de Instagram.')

    def test_reel_thumbnail_and_carousel_cannot_fall_through_as_single_image(self):
        for document in ([[3, CDN, {'extension': 'jpg'}]], [[3, CDN, {'extension': 'jpg'}]] * 2):
            with tempfile.TemporaryDirectory() as temp, patch('marketing.instagram_reference.find_extractor', side_effect=lambda name, configured: name if name == 'gallery-dl' else None):
                runner = lambda command, **kw: subprocess.CompletedProcess(command, 0, json.dumps(document), '')
                downloader = unittest.mock.Mock()
                with self.assertRaises(ReferenceError):
                    InstagramResolver(runner=runner, downloader=downloader).resolve(URL.replace('/p/', '/reel/'), Path(temp))
                downloader.assert_not_called()

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required for synthetic media fixtures')
    def test_complete_resolver_uses_no_cookies_and_downloads_actual_image(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = fixture_image(root / 'original.jpg', size='320x240')
            calls = []
            def runner(command, **kwargs):
                if command[0] == 'gallery-dl-fixture':
                    calls.append(command)
                    return subprocess.CompletedProcess(command, 0, json.dumps([[3, CDN, {'extension': 'jpg'}]]), '')
                return subprocess.run(command, **kwargs)
            with patch('marketing.instagram_reference.find_extractor', side_effect=lambda name, configured: 'gallery-dl-fixture' if name == 'gallery-dl' else None):
                resolver = InstagramResolver(runner=runner, downloader=lambda url, target: shutil.copyfile(original, target))
                media = resolver.resolve(URL, root / 'reference')
            self.assertEqual(media['sha256'], file_digest(original))
            self.assertEqual(media['kind'], 'image')
            self.assertFalse(media['visualReview'])
            self.assertIn('--config-ignore', calls[0])
            self.assertIn('--no-input', calls[0])
            self.assertFalse(any('cookie' in arg for arg in calls[0]))

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required for synthetic media fixtures')
    def test_real_synthetic_image_video_audio_and_decode_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            still = fixture_source(root / 'image')
            silent = fixture_source(root / 'silent', 'reel')
            audible = fixture_source(root / 'audible', 'reel', True)
            self.assertEqual(still['kind'], 'image')
            self.assertFalse(silent['hasAudio'])
            self.assertIsNone(silent['audio'])
            self.assertGreaterEqual(len(silent['frames']), 2)
            self.assertTrue(audible['hasAudio'])
            self.assertTrue(Path(audible['audio']['path']).is_file())
            with self.assertRaises(ReferenceError):
                inspect_media(Path(still['path']), 'reel')
            fake = root / 'fake.mp4'
            fake.write_text('<html>login required</html>')
            with self.assertRaises(ReferenceError):
                inspect_media(fake, 'reel')

    def test_image_nb_frames_na_does_not_crash(self):
        data = {'streams': [{'codec_type': 'video', 'codec_name': 'mjpeg', 'width': 320, 'height': 240, 'nb_frames': 'N/A'}], 'format': {}}
        runner = lambda args, **kw: subprocess.CompletedProcess(args, 0, json.dumps(data) if args[0] == 'ffprobe' else '', '')
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'fixture.jpg'
            path.write_bytes(b'\xff\xd8\xff' + b'synthetic signature fixture')
            self.assertEqual(inspect_media(path, 'image', runner)['kind'], 'image')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required for synthetic media fixtures')
class CrmReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        copy_contracts(self.root)

    def analysis(self, kind='image', audio=False):
        source = fixture_source(self.root / 'source', kind, audio)
        workspace = self.root / 'analysis'
        prepare_analysis(self.root, source, workspace)
        return source, workspace, fixture_review(workspace)

    def test_image_and_silent_reel_source_evidence_require_actual_files(self):
        _, workspace, review = self.analysis()
        evidence = validate_source_review(workspace)[1]
        self.assertTrue(evidence['visualReview'])
        self.assertEqual(evidence['kind'], 'image')
        self.assertNotIn('audioReview', evidence)
        review['visual']['frames'][0]['sha256'] = '0' * 64
        write_json(workspace / 'source-review.json', review)
        with self.assertRaisesRegex(AppError, 'fotogramas'):
            validate_source_review(workspace)

    def test_audio_transcription_or_pending_never_counts_as_listening(self):
        _, workspace, review = self.analysis('reel', True)
        self.assertTrue(validate_source_review(workspace)[1]['audioReview'])
        review['audio']['method'] = 'automatic_transcription'
        write_json(workspace / 'source-review.json', review)
        with self.assertRaisesRegex(AppError, 'escucha real'):
            validate_source_review(workspace)

    def test_reference_audio_end_and_all_visual_frames_must_be_reviewed(self):
        _, workspace, review = self.analysis('reel', True)
        review['audio']['segments'][0]['end'] = .2
        write_json(workspace / 'source-review.json', review)
        with self.assertRaisesRegex(AppError, 'final del audio'):
            validate_source_review(workspace)
        review['visual']['frames'] = review['visual']['frames'][:1]
        write_json(workspace / 'source-review.json', review)
        with self.assertRaisesRegex(AppError, 'muestras'):
            validate_source_review(workspace)

    def test_image_route_does_not_require_music_voice_video_or_regular_portal(self):
        source, analysis, review = self.analysis()
        workspace = self.root / 'image-production'
        brief = prepare_production(self.root, {'id': 'crm_image', 'organizationId': 'org', 'instructions': ''}, source, review, workspace, 'run')
        self.assertEqual(brief['format'], 'image')
        self.assertEqual(brief['channel'], 'crm')
        self.assertNotIn('music_selection', brief)
        self.assertFalse((self.root / 'runtime/portal').exists())
        image = fixture_image(workspace / 'output/imagen.jpg')
        (workspace / 'output/copy.txt').write_text('Una idea original para Yago.')
        write_json(workspace / 'result.json', {'status': 'ready'})
        qa = {'status': 'ready', 'blocking_issues': [], 'input_fingerprint': brief['input_fingerprint'],
              'image_sha256': file_digest(image), 'visual_review': {'status': 'performed', 'image_sha256': file_digest(image),
                  'summary': 'Synthetic offline QA declaration, not production review.'}}
        write_json(workspace / 'output/QA.json', qa)
        self.assertTrue(validate_image_output(workspace)[1]['visualReview'])
        image.write_bytes(b'changed')
        with self.assertRaises(AppError):
            validate_image_output(workspace)

    def test_reference_cannot_escape_job_directory(self):
        source = fixture_source(self.root / 'source')
        outside = fixture_image(self.root / 'outside.jpg')
        source['frames'][0] = {'path': str(outside), 'sha256': file_digest(outside), 'seconds': 0}
        workspace = self.root / 'workspace'
        workspace.mkdir()
        with self.assertRaisesRegex(AppError, 'carpeta CRM'):
            copy_reference(source, workspace)


class FakePortal:
    organization = 'org1'
    options = {'instagram': {'account': 'fixture', 'instagram_user_id': '123', 'username': 'fixture.creator', 'is_ai_generated': True, 'share_to_feed': True}}

    def __init__(self):
        self.job = {'id': 'job1', 'organizationId': self.organization, 'state': 'received', 'revision': 0,
                    'instagramUrl': URL, 'instructions': '', 'runId': None}
        self.operations, self.uploads = [], []
        self.lose_delivery = False

    def get(self, job_id):
        return {'job': copy.deepcopy(self.job)}

    def list(self):
        return [copy.deepcopy(self.job)] if self.job['state'] in ('received', 'publishing') else []

    def operation(self, job, action, run_id, **body):
        self.operations.append((action, copy.deepcopy(body)))
        if job['revision'] != self.job['revision']:
            raise AppError('stale revision')
        if action == 'claim':
            self.job.update(runId=run_id, state='publishing' if self.job['state'] == 'publishing' else 'resolving')
        elif action == 'update':
            if body['state'] == 'producing' and not body.get('referenceEvidence'):
                raise AppError('missing source review')
            self.job.update(body)
        elif action == 'fail':
            self.job.update(state='failed', failureMessage=body['message'])
        elif action == 'result':
            self.job.update(state='ready', result=copy.deepcopy(body))
        elif action == 'published':
            self.job.update(state='published', publication=body)
        self.job['revision'] += 1
        if action == 'result' and self.lose_delivery:
            raise AppError('simulated lost delivery response')
        return {'job': copy.deepcopy(self.job)}

    def upload(self, job_id, run_id, kind, path, sha):
        if file_digest(path) != sha:
            raise AppError('wrong upload hash')
        self.uploads.append(kind)
        return 'asset_' + kind


class FakePublisher:
    writes = []

    def __init__(self, package, state):
        self.package, self.state = package, state

    def snapshot(self):
        path = self.package.get('image', self.package.get('video'))
        return {'fingerprint': digest({'package': self.package, 'asset': file_digest(path), 'copy': file_digest(self.package['caption_file'])}),
                'username': self.package['username']}

    def publish(self, confirmation):
        if confirmation != self.snapshot()['fingerprint']:
            raise AppError('changed package')
        self.writes.append(confirmation)
        return {'state': 'published_verified', 'published_url': 'https://www.instagram.com/p/PublishedFixture/', 'media_id': '999'}


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg required for synthetic media fixtures')
class CrmWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        copy_contracts(self.root)
        self.portal = FakePortal()
        FakePublisher.writes = []
        self.resolver = unittest.mock.Mock()
        self.resolver.resolve.side_effect = lambda url, directory: fixture_source(directory)
        self.calls = []

        def execute(command, workspace, log_path, stop, *, prompt):
            self.calls.append((str(workspace), prompt))
            if workspace.name == 'analysis':
                fixture_review(workspace)
            else:
                fixture_image(workspace / 'output/imagen.jpg')
                (workspace / 'output/copy.txt').write_text('Contenido original de prueba.')
                write_json(workspace / 'result.json', {'status': 'ready'})

        def output_validator(workspace, kind):
            self.assertEqual(kind, 'image')
            image = workspace / 'output/imagen.jpg'
            return {'image': image, 'copy': workspace / 'output/copy.txt'}, {'sha256': file_digest(image), 'visualReview': True}

        self.worker = CrmWorker(self.portal, self.root, resolver=self.resolver, executor=execute,
                                output_validator=output_validator, publisher_factory=FakePublisher)
        self.addCleanup(patch.stopall)
        patch('marketing.crm_worker.find_codex', return_value='codex-fixture').start()
        patch('marketing.crm_worker.activity').start()

    def generate(self):
        return self.worker.process_one(self.portal.get('job1')['job'])

    def publish_command(self):
        self.portal.job.update(state='publishing', runId=None, publishRequestId='whatsapp_command_1')
        self.portal.job['revision'] += 1

    def test_link_image_analysis_generation_ready_and_zero_publication_until_command(self):
        self.assertEqual(self.generate()['state'], 'ready')
        self.assertEqual(self.portal.uploads, ['image'])
        self.assertEqual(len(self.calls), 2)
        self.assertIn('imagen estática', self.calls[1][1])
        self.assertEqual(FakePublisher.writes, [])
        self.assertFalse((self.root / 'runtime/portal').exists())
        updates = [body for action, body in self.portal.operations if action == 'update']
        self.assertEqual([x['state'] for x in updates], ['analyzing', 'producing'])
        self.assertTrue(updates[-1]['referenceEvidence']['visualReview'])
        self.publish_command()
        self.assertEqual(self.worker.process_one(self.portal.get('job1')['job'])['state'], 'published')
        self.assertEqual(len(FakePublisher.writes), 1)
        self.assertEqual(len(self.calls), 2)

    def test_source_failure_generates_nothing_and_one_short_notification(self):
        self.resolver.resolve.side_effect = ReferenceError('login_required', 'Fixture private detail. https://example.invalid/secret')
        result = self.generate()
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.portal.uploads, [])
        self.assertEqual(self.portal.job['failureMessage'], 'No pude leer esta publicación de Instagram.')
        self.assertNotIn('secret', self.portal.job['failureMessage'])

    def test_creative_image_bypasses_reference_and_only_produces_explicit_request(self):
        self.portal.job.update(sourceType='creative', instagramUrl=None, format='image',
                               instructions='Haceme una imagen sobre agentes de inteligencia artificial.')
        result = self.generate()
        self.assertEqual(result['state'], 'ready')
        self.resolver.resolve.assert_not_called()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.portal.uploads, ['image'])
        source = self.portal.job['result']['evidence']['source']
        self.assertEqual(source['origin'], 'creative')
        self.assertNotIn('visualReview', source)
        self.assertEqual(len(source['requestSha256']), 64)
        self.assertEqual(FakePublisher.writes, [])

    def test_empty_creative_request_is_not_generated(self):
        self.portal.job.update(sourceType='creative', instagramUrl=None, format='image', instructions='')
        self.assertEqual(self.generate()['state'], 'failed')
        self.resolver.resolve.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_creative_carousel_delivers_every_slide_without_a_social_publisher(self):
        self.portal.job.update(sourceType='creative', instagramUrl=None, format='carousel',
                               instructions='Creame un carrusel sobre agentes de inteligencia artificial.')
        def execute(command, workspace, log_path, stop, *, prompt):
            self.calls.append((str(workspace), prompt))
            fixture_image(workspace / 'output/contacto.jpg', color='white')
            for index, color in enumerate(('blue', 'red', 'green', 'yellow', 'purple')):
                fixture_image(workspace / f'output/slide-{index+1:02d}.jpg', color=color)
            (workspace / 'output/copy.txt').write_text('Copy del carrusel sintético.', encoding='utf-8')
            write_json(workspace / 'result.json', {'status': 'ready'})
        def validator(workspace, kind):
            self.assertEqual(kind, 'carousel')
            contact = workspace / 'output/contacto.jpg'
            items = [workspace / f'output/slide-{index+1:02d}.jpg' for index in range(5)]
            return {'carousel': contact, 'items': items, 'copy': workspace / 'output/copy.txt'}, {
                'sha256': file_digest(contact), 'visualReview': True,
                'items': [{'index': index, 'sha256': file_digest(path), 'visualReview': True} for index, path in enumerate(items)]}
        self.worker.executor, self.worker.output_validator = execute, validator
        self.worker.publisher_factory = unittest.mock.Mock(side_effect=AssertionError('No social publisher for private carousel'))
        self.assertEqual(self.generate()['state'], 'ready')
        result = self.portal.job['result']
        self.assertFalse(result['publicationSupported'])
        self.assertEqual(len(result['items']), 5)
        self.assertEqual([row['index'] for row in result['items']], list(range(5)))
        self.assertEqual(self.portal.uploads, ['carousel'] + ['image'] * 5)
        self.worker.publisher_factory.assert_not_called()
        self.publish_command()
        with self.assertRaisesRegex(AppError, 'carrusel'):
            self.worker.process_one(self.portal.get('job1')['job'])

    def test_canceled_request_never_generates_or_notifies_failure(self):
        self.portal.job['state'] = 'canceled'
        self.assertEqual(self.generate()['state'], 'skipped')
        self.assertEqual(self.calls, [])
        job = self.portal.job
        write_json(self.worker.receipt(job['id']), {'id': job['id'], 'runId': 'old-run', 'state': 'producing'})
        self.worker.once()
        self.assertEqual(json.loads(self.worker.receipt(job['id']).read_text())['state'], 'canceled')
        self.assertFalse(any(action == 'fail' for action, _ in self.portal.operations))

    def test_pending_reference_review_blocks_generation(self):
        self.worker.source_validator = lambda workspace: (_ for _ in ()).throw(AppError('listening unavailable'))
        self.assertEqual(self.generate()['state'], 'failed')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.portal.uploads, [])
        self.assertFalse(any(action == 'update' and body['state'] == 'producing' for action, body in self.portal.operations))

    def test_duplicate_delivery_and_lost_response_do_not_regenerate(self):
        self.portal.lose_delivery = True
        self.assertEqual(self.generate()['state'], 'ready')
        self.assertEqual(self.generate()['state'], 'skipped')
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.portal.uploads, ['image'])

    def test_changed_copy_after_preview_blocks_publication(self):
        self.generate()
        receipt = json.loads(self.worker.receipt('job1').read_text())
        Path(receipt['paths']['copy']).write_text('Changed after authorization')
        self.publish_command()
        self.assertEqual(self.worker.process_one(self.portal.get('job1')['job'])['state'], 'failed')
        self.assertEqual(FakePublisher.writes, [])

    def test_foreign_organization_and_unrequested_publish_are_rejected(self):
        candidate = self.portal.get('job1')['job']
        candidate['organizationId'] = 'other'
        with self.assertRaises(AppError):
            self.worker.process_one(candidate)
        self.portal.job.update(state='publishing')
        with self.assertRaises(AppError):
            self.worker.process_one(self.portal.get('job1')['job'])
        self.assertEqual(FakePublisher.writes, [])

    def test_reel_preserves_format_and_uploads_its_own_thumbnail(self):
        self.portal.job['instagramUrl'] = URL.replace('/p/', '/reel/')
        self.resolver.resolve.side_effect = lambda url, directory: fixture_source(directory, 'reel')
        music = self.root / 'content/material/music/yago-chatgpt.mp3'
        music.parent.mkdir(parents=True)
        music.write_bytes(b'Synthetic music fixture; not an actual user track.')
        style = json.loads((self.root / 'config/video-style.json').read_text())
        style['music']['source_sha256'] = file_digest(music)
        write_json(self.root / 'config/video-style.json', style)
        def executor(command, workspace, log_path, stop, *, prompt):
            self.calls.append((str(workspace), prompt))
            if workspace.name == 'analysis':
                fixture_review(workspace)
            else:
                (workspace / 'output/reel.mp4').write_bytes(b'Synthetic output double, no generation performed.')
                fixture_image(workspace / 'output/portada.png')
                fixture_image(workspace / 'output/portada.jpg')
                (workspace / 'output/copy.txt').write_text('Copy fixture')
        def validator(workspace, kind):
            self.assertEqual(kind, 'reel')
            paths = {'reel': workspace / 'output/reel.mp4', 'thumbnail': workspace / 'output/portada.png',
                     'copy': workspace / 'output/copy.txt', 'publication_cover': workspace / 'output/portada.jpg'}
            return paths, {'sha256': file_digest(paths['reel']), 'visualReview': True, 'audioReview': True}
        self.worker.executor, self.worker.output_validator = executor, validator
        self.worker.asset_reviewer = fixture_asset_review
        self.assertEqual(self.generate()['kind'], 'reel')
        self.assertEqual(self.portal.uploads, ['reel', 'thumbnail'])
        self.assertIn('reel', self.calls[-1][1])
        self.assertFalse((self.root / 'runtime/portal').exists())
        self.assertEqual(FakePublisher.writes, [])

    def test_interrupted_generation_becomes_short_failure_without_regeneration(self):
        job = self.portal.operation(self.portal.job, 'claim', 'interrupted')['job']
        write_json(self.worker.receipt('job1'), {'id': 'job1', 'runId': 'interrupted', 'state': 'producing'})
        result = self.worker.once()
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(self.portal.job['state'], 'failed')
        self.assertEqual(self.calls, [])
        self.assertLess(len(self.portal.job['failureMessage']), 100)

    def test_lost_claim_read_reconciles_then_notifies_without_generating(self):
        write_json(self.worker.receipt('job1'), {'id': 'job1', 'runId': 'claim_lost', 'state': 'claim_pending'})
        self.assertEqual(self.worker.once()['state'], 'failed')
        self.assertEqual(self.portal.job['runId'], 'claim_lost')
        self.assertEqual(self.calls, [])

    def test_interrupted_delivery_ready_is_reconciled_without_failure(self):
        self.generate()
        path = self.worker.receipt('job1')
        record = json.loads(path.read_text())
        record['state'] = 'delivery_pending'
        # Site's actual ready result exposes sha256 in addition to the nested evidence.
        self.portal.job['result']['sha256'] = record['outputEvidence']['sha256']
        write_json(path, record)
        self.worker.once()
        self.assertEqual(json.loads(path.read_text())['state'], 'ready')
        self.assertEqual(self.portal.job['state'], 'ready')
        self.assertEqual(len(self.calls), 2)

    def test_publication_failure_notification_retry_never_republishes(self):
        self.generate()
        production = json.loads(self.worker.receipt('job1').read_text())
        Path(production['paths']['copy']).write_text('Changed after preview')
        self.publish_command()
        original = self.portal.operation
        def outage(job, action, run_id, **body):
            if action == 'fail':
                raise AppError('Simulated Site outage during status notification')
            return original(job, action, run_id, **body)
        self.portal.operation = outage
        self.worker.process_one(self.portal.get('job1')['job'])
        self.assertEqual(self.portal.job['state'], 'publishing')
        self.portal.operation = original
        self.assertEqual(self.worker.once()['state'], 'failed')
        self.assertEqual(self.portal.job['state'], 'failed')
        self.assertEqual(FakePublisher.writes, [])


class CrmTransportTests(unittest.TestCase):
    def test_transport_reuses_token_only_on_dedicated_scoped_route(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_json(root / 'runtime/portal.private.json', {'base_url': 'https://reels.example.test', 'token': 'test-fixture-token-' * 3})
            write_json(root / 'runtime/crm-content.private.json', {'organizationId': 'org'})
            portal = CrmPortal(root=root)
            seen = []
            portal.opener.open = lambda request, **kw: (seen.append(request) or io.BytesIO(b'{"jobs":[]}'))
            self.assertEqual(portal.list(), [])
            req = seen[0]
            self.assertEqual(req.full_url, 'https://reels.example.test/api/integrations/crm/production/jobs')
            self.assertEqual(req.get_header('X-crm-organization-id'), 'org')
            self.assertEqual(portal.root, root / 'runtime/crm-content')
            for path in ('https://evil.test', '/../jobs', '/bad\\path'):
                with self.assertRaises(AppError):
                    portal.request(path)

    def test_public_errors_never_include_provider_diagnostics(self):
        error = AppError('Traceback: token=secret; signed URL https://example.invalid')
        for stage in ('resolving', 'analyzing', 'producing', 'publishing'):
            message = public_failure(error, stage)
            self.assertLess(len(message), 100)
            self.assertNotIn('secret', message)
            self.assertEqual(message.count('.'), 1)

    def test_upload_verifies_exact_remote_bytes_on_private_producer_endpoint(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_json(root / 'runtime/portal.private.json', {'base_url': 'https://reels.example.test', 'token': 'test-fixture-token-' * 3})
            write_json(root / 'runtime/crm-content.private.json', {'organizationId': 'org'})
            portal = CrmPortal(root=root)
            file = root / 'image.jpg'
            file.write_bytes(b'Only transport fixture bytes; not a real JPEG.')
            calls, uploaded = [], bytearray()
            def request(path, data=None, method=None, raw=None, *, run_id=None):
                calls.append((path, method, run_id))
                if path.endswith('/files'):
                    return io.BytesIO(b'{"id":"asset1","chunkSize":8388608}')
                if '/parts/' in path:
                    uploaded.extend(raw)
                    return io.BytesIO(b'{"partNumber":1}')
                if path.endswith('/complete'):
                    return io.BytesIO(b'{"id":"asset1","state":"ready"}')
                return io.BytesIO(bytes(uploaded))
            portal.request = request
            result = portal.upload('job1', 'run1', 'image', file, file_digest(file))
            self.assertEqual(result, 'asset1')
            self.assertEqual(calls[-1][0], '/jobs/job1/files/asset1')
            self.assertEqual(calls[1][2], 'run1')
            before = len(calls)
            self.assertEqual(portal.upload('job1', 'run1', 'image', file, file_digest(file)), 'asset1')
            self.assertEqual(before, len(calls))


if __name__ == '__main__':
    unittest.main()
