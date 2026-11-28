import hashlib
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from marketing.config import AppError
from marketing.production_request import collect_music, public_music_url, requirements
from marketing.store import file_digest, write_json


class ProductionRequestTests(unittest.TestCase):
    def test_legacy_music_instruction_cannot_silently_use_default(self):
        self.assertEqual(requirements({'brief': 'Quiero cumbia con locutor'})['music']['mode'], 'custom')
        self.assertEqual(requirements({'brief': 'Reel con música de fondo y textos'})['music']['mode'], 'default')
        with tempfile.TemporaryDirectory() as folder:
            with patch('marketing.production_request.shutil.which') as lookup, self.assertRaisesRegex(AppError, 'falta el audio'):
                collect_music({'brief': 'Música de Kevin'}, [], [], folder)
            lookup.assert_not_called()

    def test_uploaded_choice_is_local_and_not_replaced_by_url(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'asset-1.mp3'
            source.write_bytes(b'private music fixture')
            job = {'production_requirements': {'music': {'mode': 'custom', 'source_asset_id': 'asset-1',
                                                       'source_url': 'https://www.instagram.com/reel/example/'}}}
            files = [{'id': 'asset-1', 'name': 'cumbia.mp3', 'kind': 'source', 'state': 'ready'}]
            with patch('marketing.production_request.shutil.which') as lookup:
                result = collect_music(job, files, [str(source)], folder)
            self.assertEqual(result['sha256'], file_digest(source))
            self.assertEqual(result['selection'], 'uploaded')
            lookup.assert_not_called()

    def test_music_cache_avoids_network(self):
        with tempfile.TemporaryDirectory() as folder:
            url = 'https://www.instagram.com/reel/test-track/'
            key = hashlib.sha256(url.encode()).hexdigest()[:24]
            source = Path(folder) / (key + '.m4a')
            source.write_bytes(b'cached music fixture')
            write_json(Path(folder) / (key + '.json'), {'file': source.name, 'sha256': file_digest(source)})
            job = {'production_requirements': {'music': {'mode': 'custom', 'source_url': url}}}
            result = collect_music(job, [], [], folder, lambda *a, **k: self.fail('Must use cached local music'))
            self.assertEqual(result['selection'], 'public_track_cache')

    def test_music_urls_are_specific_public_tracks_only(self):
        for url in ('https://localhost/track.mp3', 'https://youtube.com.evil.test/watch?v=abcdefghijk',
                    'https://user:pass@instagram.com/reel/test/', 'http://instagram.com/reel/test/',
                    'https://instagram.com/person/', 'https://youtube.com/playlist?list=123',
                    'https://www.instagram.com:8443/reel/test/'):
            with self.subTest(url=url): self.assertFalse(public_music_url(url))
        for url in ('https://www.instagram.com/kevin/reel/abc/', 'https://youtu.be/abcdefghijk',
                    'https://www.youtube.com/watch?v=abcdefghijk'):
            self.assertTrue(public_music_url(url))

    def test_download_is_bounded_cookie_free_and_does_not_run_attached_commands(self):
        with tempfile.TemporaryDirectory() as folder:
            job = {'production_requirements': {'music': {'mode': 'custom', 'source_url': 'https://www.instagram.com/reel/test/'}}}
            def runner(command, **kwargs):
                self.assertEqual(command[0], 'yt-dlp.exe')
                self.assertIn('--ignore-config', command)
                self.assertIn('--no-playlist', command)
                self.assertIn('--max-filesize', command)
                self.assertNotIn('--cookies-from-browser', command)
                self.assertEqual(kwargs['timeout'], 180)
                Path(command[command.index('--output') + 1].replace('%(ext)s', 'm4a')).write_bytes(b'public fixture')
                return types.SimpleNamespace(returncode=0)
            with patch('marketing.production_request.shutil.which', return_value='yt-dlp.exe'):
                result = collect_music(job, [], [], folder, runner)
            self.assertEqual(result['selection'], 'public_track')

    def test_duplicate_source_name_requires_unambiguous_selection(self):
        job = {'production_requirements': {'music': {'mode': 'custom', 'source_name': 'song.mp3'}}}
        files = [{'id': key, 'name': 'song.mp3', 'kind': 'source', 'state': 'ready'} for key in ('a', 'b')]
        with self.assertRaisesRegex(AppError, 'único'):
            collect_music(job, files, [], '.')
