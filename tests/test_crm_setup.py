import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from marketing.config import AppError
from marketing.crm_setup import (crm_command, enable_flag, extractor_options,
                                 instagram_options, run_command, write_private_json, verify_existing_image)


class CrmSetupTests(unittest.TestCase):
    def test_prebuilt_image_must_match_embedded_commit_before_activation(self):
        with patch('marketing.crm_setup.run_command', return_value='a' * 40):
            verify_existing_image(Path('.'), 'a' * 40)
            with self.assertRaises(AppError):
                verify_existing_image(Path('.'), 'b' * 40)

    def test_invalid_prebuilt_commit_does_not_run_docker(self):
        with patch('marketing.crm_setup.run_command') as command:
            with self.assertRaises(AppError):
                verify_existing_image(Path('.'), 'latest')
            command.assert_not_called()

    def test_reuses_extractors_without_creating_another_tool_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            paths = {name: str(base / name) for name in ('gallery-dl', 'yt-dlp')}
            for value in paths.values():
                Path(value).write_text('fixture')
            runner = Mock(return_value=subprocess.CompletedProcess([], 0, '1.32.21\n', ''))
            with patch('marketing.crm_setup.find_extractor', side_effect=lambda name, _: paths[name]):
                result = extractor_options({}, base / 'not-created', runner=runner)
            self.assertEqual(result, paths)
            self.assertFalse((base / 'not-created').exists())
            self.assertTrue(all(call.kwargs['cwd'] == base for call in runner.call_args_list))

    def test_provider_error_never_exposes_captured_credentials(self):
        runner = Mock(return_value=subprocess.CompletedProcess([], 1, 'private-token', 'password=private'))
        with self.assertRaises(AppError) as caught:
            run_command(['fixture'], cwd='.', runner=runner)
        self.assertNotIn('private', str(caught.exception))

    def test_crm_token_is_not_sent_on_the_command_line(self):
        result = {'organizationId': 'org_123', 'configured': True, 'tokenSha256': 'a' * 64}
        runner = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(result), ''))
        self.assertEqual(crm_command(Path('.'), 'prepare', 'https://reels.example', runner=runner), result)
        call = runner.call_args
        self.assertNotIn('https://reels.example', ' '.join(call.args[0]))
        self.assertEqual(json.loads(call.kwargs['input']), {'action': 'prepare', 'baseUrl': 'https://reels.example'})
        self.assertNotIn('shell', call.kwargs)

    def test_malformed_connection_never_counts_as_configured(self):
        runner = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(
            {'organizationId': '../wrong', 'configured': True, 'tokenSha256': 'a' * 64}), ''))
        with self.assertRaises(AppError):
            crm_command(Path('.'), 'prepare', 'https://reels.example', runner=runner)

    def test_instagram_identity_must_match_existing_account(self):
        cli = Mock()
        cli.proxy.return_value = {'user_id': '123', 'username': 'someone_else', 'account_type': 'MEDIA_CREATOR'}
        with self.assertRaises(AppError):
            instagram_options({}, cli)
        self.assertEqual(cli.proxy.call_count, 1)

    def test_existing_instagram_settings_are_preserved(self):
        cli = Mock()
        cli.proxy.return_value = {'user_id': '123', 'username': 'yago.oyarzabal', 'account_type': 'MEDIA_CREATOR'}
        result = instagram_options({'instagram_user_id': '123', 'share_to_feed': False, 'is_ai_generated': True}, cli)
        self.assertFalse(result['share_to_feed'])
        self.assertTrue(result['is_ai_generated'])
        self.assertEqual(result['instagram_user_id'], '123')

    def test_flag_changes_preserve_other_private_settings_and_are_repeatable(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / '.env.infinite'
            path.write_bytes(b'OTHER_SECRET="unchanged"\r\nCRM_REELS_ENABLED=0\r\n# keep\r\n')
            enable_flag(path)
            first = path.read_bytes()
            enable_flag(path)
            self.assertEqual(first, path.read_bytes())
            self.assertEqual(first, b'OTHER_SECRET="unchanged"\r\nCRM_REELS_ENABLED=1\r\n# keep\r\n')

    def test_ambiguous_flag_is_preserved_without_guessing(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / '.env.infinite'
            original = 'CRM_REELS_ENABLED=0\nCRM_REELS_ENABLED=1\n'
            path.write_text(original)
            with self.assertRaises(AppError):
                enable_flag(path)
            self.assertEqual(path.read_text(), original)

    def test_private_configuration_is_written_without_temporary_leftovers(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'runtime/crm-content.private.json'
            write_private_json(path, {'organizationId': 'org_123'})
            self.assertEqual(json.loads(path.read_text()), {'organizationId': 'org_123'})
            self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])


if __name__ == '__main__':
    unittest.main()
