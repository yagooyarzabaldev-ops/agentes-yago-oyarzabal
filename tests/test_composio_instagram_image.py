"""Static-image social publication uses only fake Composio endpoints in these tests."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketing.composio_instagram_image import InstagramImagePublisher
from marketing.config import AppError
from marketing.store import file_digest


class ImageCLI:
    def __init__(self):
        self.calls = []
        self.lose_create = False
        self.lose_publish = False
        self.identity = {'user_id': '123', 'username': 'fixture.creator', 'account_type': 'BUSINESS'}

    def proxy(self, account, version, resource, method='GET', body=None):
        self.calls.append((resource, method, body))
        if resource.startswith('me?'):
            return self.identity
        if resource == '123/media':
            if self.lose_create:
                raise AppError('Simulated lost creation response')
            return {'id': '456'}
        if resource == '123/media_publish':
            if self.lose_publish:
                raise AppError('Simulated lost publication response')
            return {'id': '789'}
        if resource.startswith('456?'):
            return {'status_code': 'FINISHED'}
        if resource.startswith('789?'):
            return {'id': '789', 'username': 'fixture.creator', 'caption': 'Approved fixture copy.',
                    'media_type': 'IMAGE', 'is_ai_generated': True, 'permalink': 'https://www.instagram.com/p/Fixture789/'}
        raise AssertionError(resource)

    @property
    def writes(self):
        return [call for call in self.calls if call[1] == 'POST']


class InstagramImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.image = self.root / 'image.jpg'
        self.image.write_bytes(b'JPEG fixture double; media decoding has separate real tests.')
        self.copy = self.root / 'copy.txt'
        self.copy.write_text('Approved fixture copy.')
        self.package = {'image': str(self.image), 'caption_file': str(self.copy), 'account': 'fixture',
                        'instagram_user_id': '123', 'username': 'fixture.creator', 'is_ai_generated': True}
        self.addCleanup(patch.stopall)
        patch('marketing.composio_instagram.PROJECT_ROOT', self.root).start()
        patch('marketing.composio_instagram.report_progress', return_value=False).start()
        patch('marketing.composio_instagram.verify_download', return_value={}).start()
        patch('marketing.composio_instagram_image.inspect_media', return_value={'width': 1080, 'height': 1350}).start()
        self.cli = ImageCLI()
        self.state = self.root / 'runtime/image/state.json'
        self.publisher = InstagramImagePublisher(self.package, self.state, cli=self.cli,
            stager=lambda path, directory: {'status': 'verified', 'sha256': file_digest(path),
                                           'bytes': Path(path).stat().st_size, 's3_url': 'https://files.example.test/image.jpg'})

    def test_image_is_published_with_image_url_and_immutable_fingerprint(self):
        fingerprint = self.publisher.snapshot()['fingerprint']
        self.assertEqual(self.publisher.publish(fingerprint)['state'], 'processing')
        body = self.cli.writes[0][2]
        self.assertIn('image_url', body)
        self.assertNotIn('video_url', body)
        self.assertNotIn('media_type', body)
        self.assertTrue(body['is_ai_generated'])
        self.assertEqual(body['caption'], 'Approved fixture copy.')
        result = self.publisher.publish(fingerprint)
        self.assertEqual(result['state'], 'published_verified')
        self.assertEqual(result['media_id'], '789')
        self.publisher.publish(fingerprint)
        self.assertEqual(len(self.cli.writes), 2)

    def test_image_creation_uncertainty_and_cross_state_duplicate_are_blocked(self):
        fingerprint = self.publisher.snapshot()['fingerprint']
        self.cli.lose_create = True
        with self.assertRaises(AppError):
            self.publisher.publish(fingerprint)
        self.assertEqual(json.loads(self.state.read_text())['state'], 'create_unknown')
        self.cli.lose_create = False
        with self.assertRaises(AppError):
            self.publisher.publish(fingerprint)
        second = InstagramImagePublisher(self.package, self.root / 'runtime/other/state.json', cli=self.cli)
        with self.assertRaises(AppError):
            second.publish(fingerprint)
        self.assertEqual(len(self.cli.writes), 1)

    def test_lost_publish_response_is_never_resent(self):
        fingerprint = self.publisher.snapshot()['fingerprint']
        self.publisher.publish(fingerprint)
        self.cli.lose_publish = True
        with self.assertRaises(AppError):
            self.publisher.publish(fingerprint)
        self.assertEqual(json.loads(self.state.read_text())['state'], 'publish_unknown')
        self.cli.lose_publish = False
        with self.assertRaises(AppError):
            self.publisher.publish(fingerprint)
        self.assertEqual(len(self.cli.writes), 2)

    def test_changed_image_copy_and_account_are_not_authorized(self):
        fingerprint = self.publisher.snapshot()['fingerprint']
        self.copy.write_text('Changed caption')
        with self.assertRaises(AppError):
            self.publisher.publish(fingerprint)
        self.assertEqual(self.cli.calls, [])
        self.copy.write_text('Approved fixture copy.')
        self.cli.identity['username'] = 'another.creator'
        with self.assertRaises(AppError):
            self.publisher.publish(fingerprint)
        self.assertEqual(self.cli.writes, [])

    def test_reel_registry_key_remains_distinct_from_image(self):
        from marketing.composio_instagram import InstagramPublisher
        image = self.publisher.snapshot()
        reel = {'video_sha256': image['image_sha256'], 'instagram_user_id': image['instagram_user_id']}
        self.assertNotEqual(self.publisher._registry_key(image), InstagramPublisher._registry_key(reel))


if __name__ == '__main__':
    unittest.main()
