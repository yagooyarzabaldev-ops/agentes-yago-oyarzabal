"""Dobles de proveedor sólo para probar el gate; no acreditan percepción real."""
import copy
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from marketing import crm_asset_review as review
from marketing.config import AppError, Config
from marketing.portal_worker import brief_fingerprint
from marketing.store import digest, file_digest, write_json


class CrmAssetReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'runtime/crm/job/run/production'
        (self.workspace / 'output').mkdir(parents=True)
        self.config = Config(root=self.root, env={'OPENAI_API_KEY': 'fixture-secret-no-api'})
        write_json(self.config.runtime / 'portal-review.private.json', {'enabled': True, 'max_api_requests': 2})
        write_json(self.root / 'production/crm-asset-library.json', {'version': 1, 'fixture_only': True})
        write_json(self.root / 'config/video-style.json', {'visuals': {'minimum_distinct_images': 10, 'shot_seconds': [1.5, 2.5]}})
        assets = []
        for index in range(10):
            asset_id = f'owned-{index:02d}'
            source = self.root / f'entregas/library/{asset_id}.png'
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(f'Owned source fixture {index}; this is not an actual generated image.'.encode())
            target = self.workspace / f'assets-originales/{asset_id}.png'
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, target)
            assets.append({'image_id': asset_id, 'path': target.relative_to(self.workspace).as_posix(),
                           'sha256': file_digest(source), 'origin': 'owned_imagegen_library', 'generator': 'image_gen.imagegen',
                           'collection_id': 'test-collection', 'purpose': f'Explicar la fase {index} del sistema.',
                           'visual_description': 'Descripción sintética del fixture.',
                           'source_path': source.relative_to(self.root).as_posix(),
                           'provenance_sha256': digest('fixture provenance'), 'prompt_sha256': digest(f'prompt-{index}')})
        self.registry = {'version': 1, 'job_id': 'job', 'run_id': 'run', 'status': 'selected', 'reason': 'Test fixture',
                         'catalog_sha256': file_digest(self.root / 'production/crm-asset-library.json'), 'original_assets': assets}
        self.registry_path = self.workspace.parent / 'production-assets.json'
        write_json(self.registry_path, self.registry)
        self.brief = {'id': 'job', 'run_id': 'run', 'channel': 'crm', 'format': 'reel', 'original_assets': assets,
                      'brief': 'Explicar con una recreación las diferencias entre reglas RPA e IA.',
                      'asset_library': {'version': 1, 'status': 'selected', 'registry_sha256': file_digest(self.registry_path),
                                        'catalog_sha256': self.registry['catalog_sha256'], 'reason': 'Test fixture'}}
        self.video = self.workspace / 'output/reel.mp4'
        self.video.write_bytes(b'Test MP4 fixture; extraction mocked unless test explicitly decodes real video.')
        self.qa = {'images': [{key: asset[key] for key in ('image_id', 'path', 'sha256')} for asset in assets],
                   'video_sha256': file_digest(self.video)}
        self.plan = {'asset_usage': [{'image_id': asset['image_id'], 'start': i * 2, 'end': i * 2 + 2} for i, asset in enumerate(assets)]}
        self.save()
        self.calls = []
        self.variant = None

    def save(self):
        self.brief['input_fingerprint'] = brief_fingerprint(self.brief)
        self.expected = self.brief['input_fingerprint']
        self.qa['input_fingerprint'] = self.expected
        write_json(self.workspace / 'brief.json', self.brief)
        write_json(self.workspace / 'output/QA.json', self.qa)
        write_json(self.workspace / 'output/plan.json', self.plan)

    def prepare(self, host, folder, inputs):
        assets = {}
        for usage in inputs['usage']:
            rows = []
            indices = [math.ceil(usage['start'] * 30) + 1, math.floor((usage['start'] + usage['end']) * 30 / 2),
                       math.ceil(usage['end'] * 30) - 2]
            for index, frame in enumerate(indices):
                path = folder / f'{usage["image_id"]}-{index}.jpg'
                if not path.exists():
                    path.write_bytes(f'Synthetic decoded-frame fixture {usage["image_id"]} {index}'.encode())
                rows.append({'frame': frame, 'time': frame / 30, 'evidence': review._ref(host, path)})
            assets[usage['image_id']] = rows
        manifest = {'version': 1, 'video_sha256': inputs['video_sha256'], 'usage_sha256': digest(inputs['usage']),
                    'duration': 20, 'fps': 30, 'assets': assets}
        write_json(folder / 'frames.json', manifest)
        return manifest

    def post(self, endpoint, payload, key):
        self.assertEqual(endpoint, '/responses')
        self.assertEqual(key, 'fixture-secret-no-api')
        self.assertEqual(payload['model'], review.VISION_MODEL)
        self.assertFalse(payload['store'])
        self.calls.append(copy.deepcopy(payload))
        content = payload['input'][1]['content']
        context = [json.loads(item['text']) for item in content if item['type'] == 'input_text'
                   and item['text'].startswith('{') and 'editorial_request' in json.loads(item['text'])]
        self.assertEqual(context[0]['editorial_request'], self.brief['brief'])
        self.assertIn('metaphors/recreations', context[0]['context_role'])
        originals = [json.loads(item['text']) for item in content if item['type'] == 'input_text' and item['text'].startswith('{')
                     and json.loads(item['text']).get('label') == 'ORIGINAL']
        self.assertEqual(len([item for item in content if item['type'] == 'input_image']), len(originals) * 4)
        self.assertTrue(list((self.workspace.parent / 'crm-asset-review').glob('*/requests/*/request.json')))
        value = {'schema_version': 1, 'verdict': 'pass', 'assets': [
            {'image_id': item['image_id'], 'verdict': 'pass', 'same_original': True,
             'meaningfully_visible': True, 'supports_purpose': True,
             'observation': 'Synthetic test evaluation, not an actual observation of generated media.'} for item in originals],
            'blocking_issues': [], 'limitations': 'Fixture only; no real vision performed.'}
        if self.variant == 'uncertain':
            value['assets'][0]['verdict'] = 'uncertain'
        elif self.variant in ('same_original', 'meaningfully_visible', 'supports_purpose'):
            value['assets'][0][self.variant] = False
        elif self.variant == 'missing':
            value['assets'].pop()
        elif self.variant == 'duplicate':
            value['assets'][-1] = value['assets'][0]
        elif self.variant == 'mutation':
            self.video.write_bytes(b'Changed export during provider call')
        return {'id': f'fixture-{len(self.calls)}', 'model': review.VISION_MODEL, 'status': 'completed',
                'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(value)}]}]}

    def run_gate(self):
        return review.review_reel_assets(self.workspace, self.config, expected_input_fingerprint=self.expected)

    def mocks(self):
        return patch.object(review, '_prepare_frames', side_effect=self.prepare), patch('marketing.perceptual_review._post', side_effect=self.post)

    def test_registered_sources_and_real_request_receipts_are_required_and_cached(self):
        write_json(self.workspace / 'output/forged-asset-review.json', {'approved': True, 'unique_originals': 100})
        original_qa = (self.workspace / 'output/QA.json').read_bytes()
        media, api = self.mocks()
        with media, api:
            result = self.run_gate()
            self.assertEqual(self.run_gate(), result)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(result['unique_originals'], 10)
        self.assertEqual(result['video_sha256'], file_digest(self.video))
        self.assertTrue(result['approved'])
        self.assertFalse(Path(result['receipt']).is_relative_to(self.workspace))
        self.assertEqual(file_digest(Path(result['receipt'])), result['receipt_sha256'])
        self.assertEqual((self.workspace / 'output/QA.json').read_bytes(), original_qa)
        for path in (self.workspace.parent / 'crm-asset-review').rglob('*.json'):
            self.assertNotIn('fixture-secret-no-api', path.read_text(encoding='utf-8'))

    def test_native_pngs_with_distinct_hashes_do_not_count(self):
        self.qa['images'] = [{'image_id': f'native-{n}', 'path': f'output/native-{n}.png', 'sha256': digest(n)} for n in range(10)]
        self.save()
        media, api = self.mocks()
        with media, api, self.assertRaises(AppError):
            self.run_gate()
        self.assertEqual(self.calls, [])

    def test_forged_origin_in_brief_cannot_replace_host_registry(self):
        self.brief['original_assets'] = copy.deepcopy(self.brief['original_assets'])
        self.brief['original_assets'][0]['origin'] = 'native_graphics'
        self.save()
        with self.assertRaises(AppError):
            self.run_gate()

    def test_registered_native_origin_still_rejected(self):
        self.registry['original_assets'][0]['origin'] = 'native_graphics'
        write_json(self.registry_path, self.registry)
        self.brief['asset_library']['registry_sha256'] = file_digest(self.registry_path)
        self.save()
        with self.assertRaises(AppError):
            self.run_gate()

    def test_duplicate_original_hash_cannot_count_as_two_images(self):
        first, last = self.registry['original_assets'][0], self.registry['original_assets'][-1]
        for key in ('path', 'sha256', 'source_path'):
            last[key] = first[key]
            self.qa['images'][-1][key] = first[key]
        write_json(self.registry_path, self.registry)
        self.brief['asset_library']['registry_sha256'] = file_digest(self.registry_path)
        self.save()
        with self.assertRaises(AppError):
            self.run_gate()

    def test_missing_or_changed_host_and_workspace_files_fail_before_api(self):
        for target in (self.registry_path, self.root / 'production/crm-asset-library.json',
                       self.root / self.brief['original_assets'][0]['source_path'],
                       self.workspace / self.brief['original_assets'][0]['path']):
            with self.subTest(target=target):
                original = target.read_bytes()
                target.write_bytes(b'changed fixture')
                with self.assertRaises(AppError):
                    self.run_gate()
                target.write_bytes(original)

    def test_fingerprint_from_before_production_cannot_be_replaced_by_child(self):
        self.expected = '0' * 64
        with self.assertRaises(AppError):
            self.run_gate()

    def test_registry_for_another_job_or_run_is_rejected(self):
        for key in ('job_id', 'run_id'):
            with self.subTest(key=key):
                original = self.registry[key]
                self.registry[key] = 'another'
                write_json(self.registry_path, self.registry)
                self.brief['asset_library']['registry_sha256'] = file_digest(self.registry_path)
                self.save()
                with self.assertRaises(AppError):
                    self.run_gate()
                self.registry[key] = original

    def test_usage_requires_each_id_and_profile_minimum_without_fragments(self):
        original = copy.deepcopy(self.plan)
        for variant in ('short', 'missing', 'duplicate', 'nan'):
            self.plan = copy.deepcopy(original)
            if variant == 'short': self.plan['asset_usage'][0]['end'] = 1.49
            if variant == 'missing': self.plan['asset_usage'].pop()
            if variant == 'duplicate': self.plan['asset_usage'][-1] = self.plan['asset_usage'][0]
            if variant == 'nan': self.plan['asset_usage'][0]['start'] = float('nan')
            self.save()
            with self.subTest(variant=variant), self.assertRaises(AppError):
                self.run_gate()

    def test_disabled_existing_reviewer_does_not_accept_inventory_as_review(self):
        write_json(self.config.runtime / 'portal-review.private.json', {'enabled': False})
        with self.assertRaises(review.PerceptualReviewError) as error:
            self.run_gate()
        self.assertEqual(error.exception.code, 'review_disabled')

    def test_nonstring_asset_identifiers_fail_with_safe_domain_error(self):
        self.qa['images'][0]['image_id'] = {'forged': 'identifier'}
        self.save()
        with self.assertRaises(AppError):
            self.run_gate()
        with self.assertRaises(AppError):
            review._evaluate({'schema_version': 1, 'verdict': 'pass', 'limitations': '',
                              'blocking_issues': [], 'assets': [{'image_id': []}]}, ['owned-00'])

    def test_visual_defect_uncertainty_missing_or_duplicate_evaluation_blocks(self):
        for variant in ('uncertain', 'same_original', 'meaningfully_visible', 'supports_purpose', 'missing', 'duplicate'):
            self.variant = variant
            # Give every synthetic provider outcome a distinct input/cache identity.
            self.plan['fixture_variant'] = variant
            self.save()
            media, api = self.mocks()
            with self.subTest(variant=variant), media, api, self.assertRaises(AppError):
                self.run_gate()
        self.assertEqual(len(self.calls), 6)
        self.assertFalse(list((self.workspace.parent / 'crm-asset-review').glob('*/report.json')))

    def test_uncertain_paid_call_is_not_repeated(self):
        with patch.object(review, '_prepare_frames', side_effect=self.prepare), patch('marketing.perceptual_review._post', side_effect=TimeoutError()) as api:
            for _ in range(2):
                with self.assertRaises(review.PerceptualReviewError) as error:
                    self.run_gate()
                self.assertEqual(error.exception.code, 'review_uncertain')
            self.assertEqual(api.call_count, 1)

    def test_export_changed_during_review_is_not_approved(self):
        self.variant = 'mutation'
        media, api = self.mocks()
        with media, api, self.assertRaises(review.PerceptualReviewError) as error:
            self.run_gate()
        self.assertEqual(error.exception.code, 'review_inputs_changed')
        self.assertEqual(len(self.calls), 1)

    def test_preserved_provider_response_cannot_be_replaced(self):
        media, api = self.mocks()
        with media, api:
            self.run_gate()
            response = next((self.workspace.parent / 'crm-asset-review').glob('*/requests/*/response.json'))
            response.write_text('{}', encoding='utf-8')
            with self.assertRaises(review.PerceptualReviewError) as error:
                self.run_gate()
        self.assertEqual(error.exception.code, 'review_inputs_changed')
        self.assertEqual(len(self.calls), 2)

    def saved_report(self):
        media, api = self.mocks()
        with media, api:
            return self.run_gate()

    def validate_saved(self, report):
        # API, writes, renderer and key access must be unreachable during adoption.
        with (patch.object(review, '_request', side_effect=AssertionError('No API')),
              patch.object(review, 'write_json', side_effect=AssertionError('No writes'))):
            return review.validate_saved_reel_assets(self.workspace, report,
                Config(root=self.root, env={}), expected_input_fingerprint=self.expected)

    def final_qa_commit(self, *, extra=None):
        qa_path = self.workspace / 'output/QA.json'
        before = qa_path.read_bytes()
        qa = json.loads(before)
        qa.update(status='ready', summary='Reviewed fixture', blocking_issues=[],
                  delivery_review={'path': 'output/revision-export.json', 'sha256': digest('fixture')},
                  perceptual_review={'visual': 'performed', 'listening': 'performed', 'limits': 'Fixture only.'})
        qa.update(extra or {})
        folder = self.workspace / 'output/perceptual-review/final-fixture'
        (folder / 'before').mkdir(parents=True)
        (folder / 'before/output_QA.json').write_bytes(before)
        candidate = folder / 'QA-final.json'
        write_json(candidate, qa)
        qa_path.write_bytes(candidate.read_bytes())
        write_json(folder / 'commit.json', {'state': 'complete',
            'result': {'state': 'reviewed', 'video_sha256': file_digest(self.video)},
            'identity': {'output/reel.mp4': file_digest(self.video),
                         'output/plan.json': file_digest(self.workspace / 'output/plan.json')},
            'files': [{'target': 'output/QA.json', 'before_sha256': file_digest(folder / 'before/output_QA.json'),
                       'candidate': review._ref(self.workspace, candidate)}]})
        return folder

    def test_saved_review_validates_exact_receipts_without_api_or_mutation(self):
        report = self.saved_report()
        before = {str(path): file_digest(path) for path in self.root.rglob('*') if path.is_file()}
        self.assertEqual(self.validate_saved(report), report)
        after = {str(path): file_digest(path) for path in self.root.rglob('*') if path.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(len(self.calls), 2)

    def test_saved_review_accepts_only_legitimate_full_review_qa_fields(self):
        report = self.saved_report()
        self.final_qa_commit()
        self.assertEqual(self.validate_saved(report), report)
        self.assertEqual(len(self.calls), 2)

    def test_saved_review_rejects_nonreview_qa_change_even_with_complete_commit(self):
        report = self.saved_report()
        self.final_qa_commit(extra={'music_source_sha256': digest('changed music')})
        with self.assertRaisesRegex(AppError, 'fuera de los campos'):
            self.validate_saved(report)

    def test_saved_review_rejects_qa_claim_without_backup_or_completed_commit(self):
        report = self.saved_report()
        folder = self.final_qa_commit()
        marker = json.loads((folder / 'commit.json').read_text())
        for state in ('committing', 'request_pending', 'failed'):
            marker['state'] = state
            write_json(folder / 'commit.json', marker)
            with self.subTest(state=state), self.assertRaises(AppError):
                self.validate_saved(report)
        marker['state'] = 'complete'
        write_json(folder / 'commit.json', marker)
        (folder / 'before/output_QA.json').write_bytes(b'forged baseline')
        with self.assertRaises(AppError):
            self.validate_saved(report)

    def test_saved_review_rejects_changed_source_plan_catalog_mp4_and_report(self):
        report = self.saved_report()
        paths = [self.root / self.brief['original_assets'][0]['source_path'],
                 self.workspace / self.brief['original_assets'][0]['path'],
                 self.workspace / 'output/plan.json', self.root / 'production/crm-asset-library.json',
                 self.video, Path(report['receipt'])]
        for path in paths:
            original = path.read_bytes()
            if path.suffix == '.json':
                value = json.loads(original)
                value['unapproved_change'] = True
                write_json(path, value)
            else:
                path.write_bytes(original + b'changed')
            with self.subTest(path=path), self.assertRaises(AppError):
                self.validate_saved(report)
            path.write_bytes(original)

    def test_saved_review_rejects_changed_evaluation_response_manifest_or_pending_request(self):
        report = self.saved_report()
        evaluation = self.workspace.parent / report['evaluations'][0]['evaluation']['path']
        for path in (evaluation, evaluation.with_name('response.json'),
                     self.workspace.parent / report['frames']['path']):
            original = path.read_bytes()
            path.write_text('{}')
            with self.subTest(path=path), self.assertRaises(AppError):
                self.validate_saved(report)
            path.write_bytes(original)
        request_path = evaluation.with_name('request.json')
        receipt = json.loads(request_path.read_text(encoding='utf-8'))
        for state in ('request_pending', 'request_uncertain'):
            write_json(request_path, dict(receipt, state=state))
            with self.subTest(state=state), self.assertRaisesRegex(AppError, 'pendiente'):
                self.validate_saved(report)

    def test_saved_review_rechecks_provider_semantics_despite_rehashed_forged_approval(self):
        report = self.saved_report()
        host = self.workspace.parent
        evaluation_path = host / report['evaluations'][0]['evaluation']['path']
        response_path, request_path = evaluation_path.with_name('response.json'), evaluation_path.with_name('request.json')
        response = json.loads(response_path.read_text(encoding='utf-8'))
        raw = response['response']
        value = json.loads(raw['output'][0]['content'][0]['text'])
        value['assets'][0]['verdict'] = 'uncertain'
        raw['output'][0]['content'][0]['text'] = json.dumps(value)
        write_json(response_path, response)
        receipt = json.loads(request_path.read_text(encoding='utf-8'))
        receipt['response_sha256'] = file_digest(response_path)
        write_json(request_path, receipt)
        evaluation = json.loads(evaluation_path.read_text(encoding='utf-8'))
        evaluation.update(evaluation=value, response=review._ref(host, response_path))
        write_json(evaluation_path, evaluation)
        report['evaluations'][0]['evaluation'] = review._ref(host, evaluation_path)
        report_path = Path(report['receipt'])
        write_json(report_path, {key: val for key, val in report.items() if key not in ('receipt', 'receipt_sha256')})
        report['receipt_sha256'] = file_digest(report_path)
        with self.assertRaisesRegex(AppError, 'verificables'):
            self.validate_saved(report)

    def test_saved_review_rejects_additional_pending_request_and_wrong_exact_receipt(self):
        report = self.saved_report()
        extra = Path(report['receipt']).parent / 'requests/unreconciled/request.json'
        write_json(extra, {'state': 'request_pending'})
        with self.assertRaisesRegex(AppError, 'adicionales'):
            self.validate_saved(report)
        extra.unlink()
        forged = dict(report, receipt=str(self.workspace / 'output/report.json'))
        with self.assertRaises(AppError):
            self.validate_saved(forged)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg local requerido')
    def test_frame_evidence_is_decoded_from_actual_export_and_bound_by_hash(self):
        # Two actual lavfi colors test decoding only, never authorship or model vision.
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=red:s=90x160:r=30:d=2',
                        '-f', 'lavfi', '-i', 'color=blue:s=90x160:r=30:d=2', '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]',
                        '-map', '[v]', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(self.video)], check=True, capture_output=True)
        inputs = {'video': self.video, 'video_sha256': file_digest(self.video), 'refs': [], 'usage': [
            {'image_id': 'red', 'start': 0, 'end': 2}, {'image_id': 'blue', 'start': 2, 'end': 4}]}
        folder = self.workspace.parent / 'decoder-test'
        folder.mkdir()
        manifest = review._prepare_frames(self.workspace.parent, folder, inputs)
        self.assertEqual(manifest['duration'], 4)
        self.assertEqual([len(rows) for rows in manifest['assets'].values()], [3, 3])
        self.assertNotEqual(manifest['assets']['red'][0]['evidence']['sha256'], manifest['assets']['blue'][0]['evidence']['sha256'])
        self.assertEqual(review._prepare_frames(self.workspace.parent, folder, inputs), manifest)
        frame = self.workspace.parent / manifest['assets']['red'][0]['evidence']['path']
        frame.write_bytes(b'forged frame')
        with self.assertRaises(AppError):
            review._prepare_frames(self.workspace.parent, folder, inputs)


if __name__ == '__main__':
    unittest.main()
