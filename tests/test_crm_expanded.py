"""Expanded CRM source contracts. Synthetic media and mocked provider, no live calls."""
from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from marketing.config import AppError, Config
from marketing.crm_production import (creative_evidence, output_kind, prepare_analysis, prepare_production,
                                      validate_carousel_output, validate_source_review)
from marketing.crm_reference_audio import attach_audio_evidence, review_reference_audio, validate_audio_evidence
from marketing.crm_owned_reference import ComposioOwnedReference
from marketing.crm_worker import publication_package, publisher_for
from marketing.instagram_reference import InstagramResolver, ReferenceError, canonical_url, resolve_share
from marketing.store import file_digest, write_json
from test_crm_content import CDN, URL, copy_contracts, fixture_image, fixture_review, fixture_source


class ShareLinkTests(unittest.TestCase):
    def response(self, url, body=b''):
        result = io.BytesIO(body)
        result.url = url
        return result

    def test_share_variants_strip_tracking_and_resolve_real_publication(self):
        for path in ('/share/ABC_123/', '/share/reel/ABC_123/', '/share/p/ABC_123/'):
            value = canonical_url('https://instagram.com' + path + '?igsh=tracking')
            self.assertEqual(value, 'https://www.instagram.com' + path)
            opener = Mock()
            opener.open.return_value = self.response(URL + '?igsh=tracking')
            self.assertEqual(resolve_share(value, opener), URL)

    def test_share_canonical_html_resolves_address_without_claiming_media(self):
        opener = Mock()
        opener.open.return_value = self.response('https://www.instagram.com/share/ABC/',
            b'<meta property="og:url" content="https://www.instagram.com/p/FixtureAbc/?igsh=x">')
        self.assertEqual(resolve_share('https://www.instagram.com/share/ABC/', opener), URL)

    def test_share_keeps_essential_parameters_but_removes_tracking(self):
        self.assertEqual(canonical_url('https://instagram.com/share/ABC/?z=2&igsh=x&a=1&utm_source=chat'),
                         'https://www.instagram.com/share/ABC/?a=1&z=2')

    def test_share_redirect_or_canonical_outside_instagram_is_rejected(self):
        for final, content in [('https://127.0.0.1/private', b''),
                               ('https://www.instagram.com/share/ABC/', b'<link rel="canonical" href="https://evil.test/a">')]:
            opener = Mock()
            opener.open.return_value = self.response(final, content)
            with self.assertRaises(ReferenceError):
                resolve_share('https://www.instagram.com/share/ABC/', opener)


class OwnedFallbackTests(unittest.TestCase):
    options = {'account': 'fixture', 'username': 'fixture.owner', 'instagram_user_id': '123'}

    def test_exact_owned_permalink_uses_live_identity_and_all_carousel_pages(self):
        api = Mock()
        api.get.side_effect = [
            {'user_id': '123', 'username': 'fixture.owner', 'account_type': 'MEDIA_CREATOR'},
            {'data': [], 'paging': {'next': 'ignored-url', 'cursors': {'after': 'page2'}}},
            {'data': [{'id': '456', 'media_type': 'CAROUSEL_ALBUM', 'permalink': URL}]},
            {'data': [{'id': '1', 'media_type': 'IMAGE', 'media_url': CDN}],
             'paging': {'next': 'ignored-untrusted-next-url', 'cursors': {'after': 'child2'}}},
            {'data': [{'id': '2', 'media_type': 'VIDEO', 'media_url': CDN.replace('.jpg', '.mp4')}]},
        ]
        with tempfile.TemporaryDirectory() as temp:
            resolver = ComposioOwnedReference(self.options, api_factory=lambda *args: api)
            selected = resolver(URL, Path(temp))
            self.assertEqual(selected['kind'], 'carousel')
            self.assertEqual([row['kind'] for row in selected['items']], ['image', 'reel'])
            self.assertTrue((Path(temp) / 'authorized-source.json').is_file())
        self.assertEqual(api.get.call_args_list[-1].args, ('456/children', 'id,media_type,media_url', 'child2'))
        self.assertFalse(any('ignored-url' in str(call) for call in api.get.call_args_list))

    def test_foreign_account_and_unowned_url_never_use_signed_cdn(self):
        for identity, rows in [({'user_id': '999', 'username': 'other', 'account_type': 'BUSINESS'}, []),
                               ({'user_id': '123', 'username': 'fixture.owner', 'account_type': 'BUSINESS'},
                                [{'id': '456', 'media_type': 'IMAGE', 'permalink': URL.replace('FixtureAbc', 'Other'), 'media_url': CDN}])]:
            api = Mock()
            api.get.side_effect = [identity, {'data': rows}]
            with tempfile.TemporaryDirectory() as temp, self.assertRaises(ReferenceError):
                ComposioOwnedReference(self.options, api_factory=lambda *args: api)(URL, Path(temp))

    def test_incomplete_carousel_or_unsafe_cdn_fails_as_a_whole(self):
        api = Mock()
        api.get.side_effect = [
            {'user_id': '123', 'username': 'fixture.owner', 'account_type': 'BUSINESS'},
            {'data': [{'id': '456', 'media_type': 'CAROUSEL_ALBUM', 'permalink': URL}]},
            {'data': [{'id': '1', 'media_type': 'IMAGE', 'media_url': CDN},
                      {'id': '2', 'media_type': 'IMAGE', 'media_url': 'https://127.0.0.1/private'}]},
        ]
        with tempfile.TemporaryDirectory() as temp, self.assertRaises(ReferenceError):
            ComposioOwnedReference(self.options, api_factory=lambda *args: api)(URL, Path(temp))


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Synthetic FFmpeg fixtures required')
class ExpandedMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        copy_contracts(self.root)

    def carousel(self):
        original1 = fixture_source(self.root / 'original1')
        original2 = fixture_source(self.root / 'original2', 'reel')
        document = [[3, CDN, {'extension': 'jpg'}],
                    [3, CDN.replace('.jpg', '.mp4'), {'extension': 'mp4'}]]
        def runner(command, **kwargs):
            if command[0] == 'fixture-extractor':
                return subprocess.CompletedProcess(command, 0, json.dumps(document), '')
            return subprocess.run(command, **kwargs)
        def downloader(url, target):
            shutil.copyfile(original1['path'] if '.jpg' in url else original2['path'], target)
        with patch('marketing.instagram_reference.find_extractor', side_effect=lambda name, configured: 'fixture-extractor' if name == 'gallery-dl' else None):
            return InstagramResolver(runner=runner, downloader=downloader).resolve(URL, self.root / 'reference')

    def test_mixed_carousel_retains_both_real_files_order_frames_and_hashes(self):
        source = self.carousel()
        self.assertEqual(source['kind'], 'carousel')
        self.assertEqual([item['kind'] for item in source['items']], ['image', 'reel'])
        self.assertEqual([item['index'] for item in source['items']], [0, 1])
        self.assertTrue(all(Path(item['path']).is_file() for item in source['items']))
        analysis = self.root / 'analysis'
        copied = prepare_analysis(self.root, source, analysis)
        self.assertEqual(len(copied['items']), 2)
        self.assertNotEqual(copied['items'][0]['path'], copied['items'][1]['path'])
        self.assertTrue(all((analysis / item['path']).is_file() for item in copied['items']))
        item_reviews = []
        for item in copied['items']:
            item_reviews.append({'status': 'ready', 'kind': item['kind'], 'source_sha256': item['sha256'],
                'idea': 'Synthetic idea only for an offline fixture.', 'adaptation': 'Synthetic coherent adaptation for a fixture.',
                'visual': {'status': 'performed', 'summary': 'Synthetic review declaration for an offline fixture.',
                           'frames': [{'path': frame['path'], 'sha256': frame['sha256']} for frame in item['frames']]},
                'audio': {'status': 'not_present'}})
        review = {'status': 'ready', 'kind': 'carousel', 'source_sha256': source['sha256'],
                  'idea': 'Synthetic carousel with an ordered narrative.', 'adaptation': 'Synthetic original ordered adaptation.',
                  'items': item_reviews}
        write_json(analysis / 'source-review.json', review)
        write_json(analysis / 'result.json', {'status': 'ready'})
        evidence = validate_source_review(analysis)[1]
        self.assertEqual(len(evidence['items']), 2)
        review['items'].pop()
        write_json(analysis / 'source-review.json', review)
        with self.assertRaisesRegex(AppError, 'elementos'):
            validate_source_review(analysis)

    def test_creative_format_and_reference_claim_are_explicit(self):
        job = {'id': 'fixture', 'organizationId': 'org', 'sourceType': 'creative', 'instagramUrl': None,
               'format': 'image', 'instructions': 'Haceme una imagen original sobre agentes IA.'}
        evidence = creative_evidence(job)
        workspace = self.root / 'creative'
        brief = prepare_production(self.root, job, None, None, workspace, 'run1')
        self.assertEqual(brief['creative_request_sha256'], evidence['requestSha256'])
        self.assertIsNone(brief['source'])
        self.assertFalse((workspace / 'source.json').exists())
        self.assertFalse((workspace / 'source-review.json').exists())
        self.assertNotIn('music_selection', brief)
        with self.assertRaises(AppError):
            creative_evidence(dict(job, instagramUrl=URL))
        with self.assertRaises(AppError):
            creative_evidence(dict(job, format='auto'))
        self.assertEqual(output_kind({'format': 'image'}, {'kind': 'reel'}), 'image')
        self.assertEqual(output_kind({'format': None}, {'kind': 'carousel'}), 'carousel')

    def test_carousel_export_requires_every_distinct_slide_and_stays_private(self):
        job = {'id': 'fixture', 'organizationId': 'org', 'sourceType': 'creative', 'instagramUrl': None,
               'format': 'carousel', 'instructions': 'Creame un carrusel sobre automatización con agentes.'}
        workspace = self.root / 'carousel-production'
        brief = prepare_production(self.root, job, None, None, workspace, 'run')
        slides = []
        for index, color in enumerate(('blue', 'red', 'green', 'yellow', 'purple')):
            path = fixture_image(workspace / f'output/slide-{index+1:02d}.jpg', color=color)
            slides.append({'index': index, 'path': path.relative_to(workspace).as_posix(), 'sha256': file_digest(path),
                           'visual_review': {'status': 'performed', 'summary': 'Synthetic offline review declaration, no production perception.'}})
        contact = fixture_image(workspace / 'output/contacto.jpg', color='white', size='1080x1080')
        (workspace / 'output/copy.txt').write_text('Copy de prueba sintética.', encoding='utf-8')
        qa = {'status': 'ready', 'input_fingerprint': brief['input_fingerprint'], 'blocking_issues': [], 'slides': slides,
              'contact_sheet': {'path': 'output/contacto.jpg', 'sha256': file_digest(contact),
                                'visual_review': {'status': 'performed', 'summary': 'Synthetic contact review declaration, not actual visual approval.'}}}
        write_json(workspace / 'output/QA.json', qa)
        write_json(workspace / 'result.json', {'status': 'ready'})
        paths, evidence = validate_carousel_output(workspace)
        self.assertEqual(len(paths['items']), 5)
        self.assertEqual(len(evidence['items']), 5)
        package = publication_package({'instagram': {'account': 'fixture', 'instagram_user_id': '1',
                                      'username': 'fixture', 'is_ai_generated': True}}, 'carousel', paths)
        self.assertFalse(package['publicationSupported'])
        with self.assertRaisesRegex(AppError, 'privado'):
            publisher_for(package, workspace / 'state.json')
        qa['slides'] = qa['slides'][:1]
        write_json(workspace / 'output/QA.json', qa)
        with self.assertRaisesRegex(AppError, 'láminas'):
            validate_carousel_output(workspace)

    def acoustic_workspace(self):
        source = fixture_source(self.root / 'audible', 'reel', True)
        workspace = self.root / 'analysis'
        copied = prepare_analysis(self.root, source, workspace)
        fixture_review(workspace)
        write_json(self.root / 'runtime/portal-review.private.json', {'enabled': True, 'max_api_requests': 32})
        return workspace, copied

    def response(self, payload):
        encoded = payload['messages'][1]['content'][1]['input_audio']['data']
        with wave.open(io.BytesIO(base64.b64decode(encoded)), 'rb') as stream:
            duration = stream.getnframes() / stream.getframerate()
        value = {'status': 'analyzed', 'ranges': [{'start': 0, 'end': duration,
                  'observation': 'Synthetic mocked acoustic findings, not real listening.'}], 'limitations': 'Offline fixture.'}
        return {'id': 'mock-acoustic', 'model': 'gpt-audio-1.5',
                'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(value)}}], 'usage': {'total_tokens': 1}}

    def test_acoustic_model_receives_real_pcm_reuses_receipt_and_rejects_changed_response(self):
        workspace, source = self.acoustic_workspace()
        config = Config(root=self.root, env={'OPENAI_API_KEY': 'synthetic-key-not-real'})
        calls = []
        def post(endpoint, payload, key):
            calls.append((endpoint, payload))
            return self.response(payload)
        with patch('marketing.perceptual_review._post', side_effect=post):
            review_reference_audio(workspace, config)
            review_reference_audio(workspace, config)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], '/chat/completions')
        self.assertEqual(calls[0][1]['modalities'], ['text'])
        self.assertFalse(calls[0][1]['store'])
        attach_audio_evidence(workspace)
        review, evidence = validate_source_review(workspace)
        self.assertTrue(evidence['audioReview'])
        self.assertEqual(review['audio']['method'], 'audio_model')
        ref = review['audio']['requests'][0]['evaluation']
        evaluation_path = workspace / ref['path']
        evaluation = json.loads(evaluation_path.read_text())
        (workspace / evaluation['response']['path']).write_text('{}')
        with self.assertRaisesRegex(AppError, 'respuesta'):
            validate_audio_evidence(workspace, source, review['audio'])

    def test_uncertain_acoustic_request_is_never_replayed(self):
        workspace, _ = self.acoustic_workspace()
        config = Config(root=self.root, env={'OPENAI_API_KEY': 'synthetic-key-not-real'})
        with patch('marketing.perceptual_review._post', side_effect=TimeoutError()) as post:
            for _ in range(2):
                with self.assertRaises(AppError):
                    review_reference_audio(workspace, config)
            self.assertEqual(post.call_count, 1)


if __name__ == '__main__':
    unittest.main()
