"""Owned-asset selection with synthetic offline images; no production/media API calls."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from marketing.config import AppError
from marketing.crm_assets import CATALOG_PATH, REGISTRY_NAME, checked_path, prepare_original_assets
from marketing.crm_production import prepare_production
from marketing.portal_worker import brief_fingerprint
from marketing.store import file_digest, write_json

REPO = Path(__file__).resolve().parents[1]


class CrmAssetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'runtime/crm-content/job/production'
        self.workspace.mkdir(parents=True)
        self.job = {'id': 'job', 'sourceType': 'creative', 'format': 'reel',
                    'instructions': 'Un reel sobre la oficina de agentes de marketing.'}
        self.catalog = json.loads((REPO / CATALOG_PATH).read_text(encoding='utf-8'))
        self.collection = self.catalog['collections'][0]
        self.base = self.root / self.collection['source_root']
        (self.base / 'assets').mkdir(parents=True)
        originals, prompts = [], []
        for index, entry in enumerate(self.collection['assets']):
            path = self.base / entry['path']
            Image.new('RGB', (640, 800), (index * 20, 128, 200)).save(path)
            entry.update(sha256=file_digest(path), dimensions=[640, 800])
            text = f'Synthetic fixture original {index}; no real image generation claimed.'
            entry['prompt_sha256'] = hashlib.sha256(text.encode()).hexdigest()
            originals.append({'path': entry['path'], 'sha256': entry['sha256']})
            prompts.append({'path': entry['path'], 'prompt': text})
        write_json(self.base / 'output/procedencia.json', {'images': originals})
        write_json(self.base / 'image-prompts.json', {'generator': 'image_gen.imagegen', 'images': prompts})
        self.collection['provenance_sha256'] = file_digest(self.base / 'output/procedencia.json')
        self.collection['prompts_sha256'] = file_digest(self.base / 'image-prompts.json')
        self.save_catalog()

    def save_catalog(self):
        write_json(self.root / CATALOG_PATH, self.catalog)

    def prepare(self, job=None, review=None, source=None):
        return prepare_original_assets(self.root, self.workspace, job or self.job, review, source, 'run1')

    def test_selection_copies_only_exact_originals_and_pins_external_registry(self):
        (self.base / 'assets/private-unlisted.png').write_bytes(b'not authorized')
        (self.root / 'runtime/portal/client').mkdir(parents=True)
        (self.root / 'runtime/portal/client/secret.txt').write_text('client data')
        result = self.prepare()
        self.assertEqual(result['asset_library']['status'], 'selected')
        self.assertEqual(len(result['original_assets']), 10)
        self.assertEqual(len({entry['sha256'] for entry in result['original_assets']}), 10)
        self.assertEqual(len(list((self.workspace / 'assets-originales').iterdir())), 10)
        self.assertFalse((self.workspace / 'runtime').exists())
        for entry in result['original_assets']:
            self.assertEqual(file_digest(self.workspace / entry['path']), entry['sha256'])
            self.assertEqual(file_digest(self.root / entry['source_path']), entry['sha256'])
            self.assertEqual(entry['origin'], 'owned_imagegen_library')
            self.assertGreater(len(entry['purpose']), 20)
        registry = self.workspace.parent / REGISTRY_NAME
        self.assertEqual(file_digest(registry), result['asset_library']['registry_sha256'])
        saved = json.loads(registry.read_text(encoding='utf-8'))
        self.assertEqual(saved['original_assets'], result['original_assets'])
        self.assertEqual((saved['job_id'], saved['run_id']), ('job', 'run1'))

    def test_unrelated_topic_never_reads_or_copies_library_media(self):
        with patch('marketing.crm_assets._collection_assets') as read_assets:
            result = self.prepare(dict(self.job, instructions='Un reel sobre una peluquería de Villa Constitución.'))
        read_assets.assert_not_called()
        self.assertEqual(result['original_assets'], [])
        self.assertEqual(result['asset_library']['status'], 'not_relevant')
        self.assertFalse((self.workspace / 'assets-originales').exists())

    def test_review_idea_can_select_but_explicit_new_images_or_no_robots_prevents_reuse(self):
        review = {'idea': self.job['instructions']}
        for text in ('Quiero imágenes nuevas para ese reel.', 'Hacelo sin robots.'):
            with self.subTest(text=text), patch('marketing.crm_assets._collection_assets') as load:
                result = self.prepare(dict(self.job, instructions=text), review)
                self.assertEqual(result['asset_library']['status'], 'not_relevant')
                load.assert_not_called()
                (self.workspace.parent / REGISTRY_NAME).unlink()
        result = self.prepare(dict(self.job, instructions='Adaptá el concepto de la referencia.'), review)
        self.assertEqual(result['asset_library']['status'], 'selected')

    def test_source_review_adaptation_is_not_a_selection_instruction(self):
        result = self.prepare(dict(self.job, instructions='Haceme un reel de cocina.'),
                              {'idea': 'Una receta de pan.', 'adaptation': self.job['instructions']})
        self.assertEqual(result['asset_library']['status'], 'not_relevant')

    def test_user_rpa_ai_example_selects_concept_specific_purposes_before_source_topic(self):
        job = dict(self.job, instructions='Creame un reel explicando diferencia RPA e IA')
        result = self.prepare(job, {'idea': self.job['instructions']})
        self.assertEqual(result['asset_library']['status'], 'selected')
        self.assertEqual(len(result['original_assets']), 10)
        self.assertTrue(all(row['selection_theme'] == 'rpa-versus-ai' for row in result['original_assets']))
        self.assertIn('RPA', result['original_assets'][2]['purpose'])
        self.assertIn('IA generativa', result['original_assets'][4]['purpose'])
        self.assertIn('metáforas', result['asset_library']['reason'])

    def test_ia_is_a_complete_word_not_a_fragment_of_familia(self):
        job = dict(self.job, instructions='Un reel sobre automatización para una familia.')
        result = self.prepare(job)
        self.assertEqual(result['asset_library']['status'], 'not_relevant')

    def test_automation_workflow_with_ai_can_use_audited_conceptual_candidates(self):
        result = self.prepare(dict(self.job, instructions='Explicá flujos con inteligencia artificial y decisiones.'))
        self.assertEqual(result['asset_library']['status'], 'selected')
        self.assertTrue(all(row['selection_theme'] == 'intelligent-automation' for row in result['original_assets']))

    def test_missing_catalog_is_explicit_without_invented_assets(self):
        (self.root / CATALOG_PATH).unlink()
        result = self.prepare()
        self.assertEqual(result['asset_library']['status'], 'unavailable')
        self.assertEqual(result['original_assets'], [])

    def test_modified_image_fails_before_any_asset_copy(self):
        (self.base / 'assets/10.png').write_bytes(b'changed image')
        with self.assertRaisesRegex(AppError, 'huella'):
            self.prepare()
        self.assertFalse((self.workspace / 'assets-originales').exists())
        self.assertFalse((self.workspace.parent / REGISTRY_NAME).exists())

    def test_modified_provenance_fails_even_with_valid_image_hashes(self):
        (self.base / 'output/procedencia.json').write_text('{}')
        with self.assertRaisesRegex(AppError, 'huella'):
            self.prepare()

    def test_duplicate_image_and_reference_hash_cannot_count_as_original(self):
        entry = self.collection['assets'][0]
        with self.assertRaisesRegex(AppError, 'referencia'):
            self.prepare(source={'sha256': 'a' * 64, 'items': [{'frames': [{'sha256': entry['sha256']}]}]})
        self.collection['assets'][1]['sha256'] = entry['sha256']
        self.save_catalog()
        with self.assertRaisesRegex(AppError, 'duplicado'):
            self.prepare()

    def test_no_material_path_or_foreign_collection_can_expand_the_allowlist(self):
        self.collection['assets'][0]['path'] = '../../runtime/portal/client/secret.png'
        self.save_catalog()
        with self.assertRaisesRegex(AppError, 'inválido'):
            self.prepare()
        self.collection['source_root'] = 'runtime/portal/client'
        self.save_catalog()
        with self.assertRaisesRegex(AppError, 'permitido'):
            self.prepare()

    def test_existing_registry_and_workspace_evidence_are_never_overwritten(self):
        result = self.prepare()
        record = (self.workspace.parent / REGISTRY_NAME).read_bytes()
        with self.assertRaisesRegex(AppError, 'ya existe'):
            self.prepare()
        self.assertEqual((self.workspace.parent / REGISTRY_NAME).read_bytes(), record)
        brief = {'id': 'job', **result}
        before = brief_fingerprint(brief)
        brief['original_assets'][0]['purpose'] += ' changed'
        self.assertNotEqual(brief_fingerprint(brief), before)

    def test_copy_retains_verified_bytes_if_library_changes_after_read(self):
        from marketing import crm_assets
        read = crm_assets._read_bytes

        def mutate_after_read(root, relative, **kwargs):
            data = read(root, relative, **kwargs)
            if relative.endswith('/assets/01.png'):
                (Path(root) / relative).write_bytes(b'changed after verified read')
            return data

        with patch('marketing.crm_assets._read_bytes', side_effect=mutate_after_read):
            result = self.prepare()
        entry = result['original_assets'][0]
        self.assertEqual(file_digest(self.workspace / entry['path']), entry['sha256'])
        self.assertNotEqual(file_digest(self.root / entry['source_path']), entry['sha256'])

    def test_symlink_file_and_parent_are_rejected_even_inside_library(self):
        target = self.base / 'assets/01.png'
        original = self.base / 'permitted.png'
        target.rename(original)
        try:
            target.symlink_to(original)
        except OSError:
            self.skipTest('OS does not permit creation of symlinks in this fixture')
        with self.assertRaisesRegex(AppError, 'enlaces'):
            self.prepare()
        target.unlink()
        original.rename(target)
        directory = self.base / 'assets'
        renamed = self.base / 'original-directory'
        directory.rename(renamed)
        directory.symlink_to(renamed, target_is_directory=True)
        with self.assertRaisesRegex(AppError, 'enlaces'):
            self.prepare()

    @unittest.skipUnless(os.name == 'nt', 'Windows junction test')
    def test_windows_junction_parent_is_rejected(self):
        directory = self.base / 'assets'
        renamed = self.base / 'original-directory'
        directory.rename(renamed)
        result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(directory), str(renamed)],
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        try:
            with self.assertRaisesRegex(AppError, 'junctions'):
                self.prepare()
        finally:
            os.rmdir(directory)

    def test_checked_paths_reject_traversal_absolute_and_alternate_streams(self):
        for relative in ('../private', '/root/file', 'C:/private', 'assets/file:secret', 'assets\\01.png', 'assets//01.png'):
            with self.subTest(relative=relative), self.assertRaises(AppError):
                checked_path(self.root, relative)

    def test_symlink_lstat_blocks_source_before_open_on_any_platform(self):
        original_stat = Path.lstat
        target = self.base / 'assets/01.png'

        def linked(path, *args, **kwargs):
            if path == target:
                return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
            return original_stat(path, *args, **kwargs)

        with patch.object(Path, 'lstat', linked), self.assertRaisesRegex(AppError, 'enlaces'):
            self.prepare()

    def test_preparation_fingerprints_selection_and_uses_host_telemetry(self):
        # Isolate the integration from music/portal setup; assets are real fixture files.
        parent = self.root / 'runtime/crm-content/integration'
        workspace = parent / 'production'

        def create_workspace(root, snapshot, directory, run_id, **kwargs):
            Path(directory).mkdir(parents=True)
            return {'id': self.job['id'], 'run_id': run_id, 'reference_images': []}

        with patch('marketing.crm_production.prepare_workspace', side_effect=create_workspace):
            job = dict(self.job, instructions='Creame un reel explicando diferencia RPA e IA')
            brief = prepare_production(self.root, job, None, None, workspace, 'run2')
        self.assertEqual(brief['input_fingerprint'], brief_fingerprint(brief))
        self.assertEqual(len(brief['original_assets']), 10)
        self.assertEqual(brief['original_assets'][0]['selection_theme'], 'rpa-versus-ai')
        self.assertEqual(file_digest(parent / REGISTRY_NAME), brief['asset_library']['registry_sha256'])
        rules = (workspace / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertIn('no usar python -m marketing.telemetry', rules)
        self.assertIn('asset_usage:[{image_id,start,end}]', rules)
        self.assertIn('REUTILIZADAS', rules)


if __name__ == '__main__':
    unittest.main()
