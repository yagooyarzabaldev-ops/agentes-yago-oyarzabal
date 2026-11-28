"""Contract regressions using explicit synthetic evidence, never media approval."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest

from marketing.config import AppError
from marketing.delivery_review import validate_delivery_review
from marketing.store import file_digest, write_json


def install_delivery_review_fixture(root, qa, duration=67, brief=None):
    """Install explicitly synthetic evidence for worker unit tests; return ffprobe fixture.

    Mutates qa only, writes output/plan.json, portada.png and review fixtures.
    It performs no real review and is never used by production code.
    """
    root = Path(root)
    def artifact(name, text):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return {'path': name, 'sha256': file_digest(path)}
    notes = artifact('review/synthetic-notes.txt', 'Synthetic review for unit tests only; no actual listening or viewing.')
    thumbnail = artifact('output/portada.png', 'Synthetic representative thumbnail fixture only.')
    plan = {'visual_mode': qa.get('visual_mode', 'recreation'), 'scenes': [{'id': 'fixture', 'start': 0, 'end': duration}]}
    references = {}
    for row in (brief or {}).get('references', []) + (brief or {}).get('reference_images', []):
        key = row.get('url') or row.get('source_url') or row.get('path')
        if key:
            references[key] = {'reference': key, 'scene_ids': ['fixture'], 'decisions': 'Synthetic applied reference.',
                               'lighting_adaptation': 'Synthetic lighting adaptation.', 'evidence': notes}
    if references:
        plan['reference_applications'] = list(references.values())
    write_json(root / 'output/plan.json', plan)
    samples = [{'time': time, 'evidence': artifact(f'review/synthetic-frame-{i}.png', f'Synthetic frame fixture {i}')}
               for i, time in enumerate((1 / 30, duration / 2, duration - 1 / 30))]
    ranges = [{'start': 0, 'end': duration, 'observation': 'Synthetic complete review interval.', 'evidence': notes}]
    review = {'schema_version': 1, 'video_sha256': qa['video_sha256'], 'plan_sha256': file_digest(root / 'output/plan.json'),
              'visual': {'status': 'performed', 'method': 'human_visual', 'reviewer': 'synthetic-fixture', 'ranges': ranges,
                         'scenes': [{'scene_id': 'fixture', 'samples': samples, 'subject_visible': True,
                                     'framing_observation': 'Synthetic complete framing.'}],
                         'thumbnail': {'evidence': thumbnail, 'observation': 'Synthetic representative image.',
                                       'representative': True, 'source_scene_id': 'fixture'}},
              'audio': {'status': 'performed', 'method': 'human_listening', 'reviewer': 'synthetic-fixture', 'ranges': ranges}}
    write_json(root / 'review/synthetic-export.json', review)
    qa['delivery_review'] = {'path': 'review/synthetic-export.json', 'sha256': file_digest(root / 'review/synthetic-export.json')}
    qa['perceptual_review'] = {'visual': 'performed', 'listening': 'performed', 'limits': 'Synthetic unit-test fixture only.'}
    return {'format': {'duration': str(duration)}, 'streams': [
        {'codec_type': 'video', 'codec_name': 'h264', 'width': 1080, 'height': 1920, 'avg_frame_rate': '30/1',
         'duration': str(duration), 'start_time': '0'},
        {'codec_type': 'audio', 'codec_name': 'aac', 'duration': str(duration), 'start_time': '0'}]}


class DeliveryReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sha = 'a' * 64
        source = self.artifact('material/source.mp4', 'Synthetic source fixture, not actual video.')
        notes = self.artifact('review/observations.txt', 'Synthetic review fixture. No actual perception was performed.')
        self.brief = {'requested_duration_seconds': 45, 'references': [{'url': 'https://example.test/reference'}]}
        self.qa = {'video_sha256': self.sha, 'visual_mode': 'documentary', 'voice_mode': 'narrator'}
        self.metadata = {'format': {'duration': '45'}, 'streams': [
            {'codec_type': 'video', 'avg_frame_rate': '30/1', 'duration': '45', 'start_time': '0'},
            {'codec_type': 'audio', 'duration': '45', 'start_time': '0'}]}
        self.plan = {'visual_mode': 'documentary', 'sources': {'clip': source['path']}, 'source_roles': [], 'scenes': [],
                     'reference_applications': [{'reference': 'https://example.test/reference', 'scene_ids': ['s2'],
                                                'decisions': 'Fondo claro de barbería durante la escena del proceso.',
                                                'lighting_adaptation': 'Pared clara igual que la toma, evitar marco oscuro.',
                                                'evidence': notes}]}
        visual_scenes = []
        for i, role in enumerate(('antes', 'proceso', 'resultado')):
            a, b = 15 * i, 15 * (i + 1)
            key = f's{i + 1}'
            self.plan['source_roles'].append({'id': role, 'source': 'clip', 'source_sha256': source['sha256'],
                                             'role': role, 'source_start': a, 'source_end': b,
                                             'observation': f'Anotación sintética de {role}', 'evidence': notes})
            self.plan['scenes'].append({'id': key, 'start': a, 'end': b, 'source': 'clip', 'source_start': a,
                                       'speed': 1, 'role': role, 'source_role_id': role})
            samples = [{'time': t, 'evidence': self.artifact(f'review/{key}-{j}.png', f'Synthetic frame {key}-{j}.')}
                       for j, t in enumerate((a + 1 / 30, (a + b) / 2, b - 1 / 30))]
            visual_scenes.append({'scene_id': key, 'samples': samples, 'subject_visible': True,
                                  'framing_observation': 'Fixture de cara completa y texto fuera de la cara.'})
        self.review = {'schema_version': 1, 'video_sha256': self.sha,
                       'visual': {'status': 'performed', 'method': 'human_visual', 'reviewer': 'synthetic-fixture',
                                  'ranges': [{'start': 0, 'end': 45, 'observation': 'Fixture de recorrido visual completo.', 'evidence': notes}],
                                  'scenes': visual_scenes},
                       'audio': {'status': 'performed', 'method': 'human_listening', 'reviewer': 'synthetic-fixture',
                                 'ranges': [{'start': 0, 'end': 45, 'observation': 'Fixture de escucha completa.', 'evidence': notes}]}}
        self.thumbnail = self.artifact('output/portada.png', 'Synthetic result thumbnail fixture.')
        self.review['visual']['thumbnail'] = {'evidence': self.thumbnail, 'observation': 'Fixture del resultado real.',
                                             'representative': True, 'source_scene_id': 's3'}
        self.save()

    def artifact(self, name, contents):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding='utf-8')
        return {'path': name, 'sha256': file_digest(path)}

    def save(self):
        write_json(self.root / 'output/plan.json', self.plan)
        self.review['plan_sha256'] = file_digest(self.root / 'output/plan.json')
        write_json(self.root / 'review/export.json', self.review)
        self.qa['delivery_review'] = {'path': 'review/export.json', 'sha256': file_digest(self.root / 'review/export.json')}

    def validate(self):
        return validate_delivery_review(self.root, self.brief, self.qa, self.plan, self.metadata, self.sha)

    def assert_rejected(self, message):
        self.save()
        with self.assertRaisesRegex(AppError, message):
            self.validate()

    def test_complete_evidence_returns_exact_gate_receipt(self):
        self.assertEqual(self.validate(), {
            'gate_version': 1, 'passed': True, 'video_sha256': self.sha, 'video_duration_seconds': 45,
            'audio_duration_seconds': 45, 'visual_review': 'performed', 'listening_review': 'performed',
            'review_sha256': self.qa['delivery_review']['sha256'], 'scene_count': 3, 'references_checked': True,
            'reference_count': 1, 'thumbnail_sha256': self.thumbnail['sha256'], 'thumbnail_review': 'performed'})

    def test_pending_audio_does_not_become_approved_by_asr_or_levels(self):
        self.review['audio']['status'] = 'pending'
        self.qa['checks'] = [{'name': '88/88 words and LUFS', 'evidence': 'ASR passed'}]
        self.assert_rejected('audio.*pendiente')

    def test_asr_is_not_a_listening_method(self):
        self.review['audio']['method'] = 'faster_whisper'
        self.assert_rejected('audio.*método')

    def test_bare_performed_flags_are_not_review_evidence(self):
        self.review['audio'] = {'status': 'performed', 'method': 'human_listening', 'reviewer': 'test'}
        self.assert_rejected('rangos')

    def test_old_video_hash_cannot_approve_new_export(self):
        self.review['video_sha256'] = 'b' * 64
        self.assert_rejected('otro export')

    def test_changed_review_document_fails_its_digest(self):
        with (self.root / 'review/export.json').open('a') as out:
            out.write('\n')
        with self.assertRaisesRegex(AppError, 'cambió la evidencia'):
            self.validate()

    def test_editing_roles_or_crops_invalidates_plan_review(self):
        self.plan['scenes'][0]['crop'] = [0, 0, 100, 100]
        write_json(self.root / 'output/plan.json', self.plan)
        with self.assertRaisesRegex(AppError, 'otro plan'):
            self.validate()

    def test_in_memory_plan_cannot_differ_from_hash_bound_file(self):
        self.plan['scenes'][0]['role'] = 'resultado'
        with self.assertRaisesRegex(AppError, 'plan recibido'):
            self.validate()

    def test_45_second_container_does_not_hide_truncated_audio(self):
        self.metadata['streams'][1]['duration'] = '22.5'
        with self.assertRaisesRegex(AppError, 'streams.*completos'):
            self.validate()

    def test_missing_audio_stream_duration_is_not_inferred_from_container(self):
        del self.metadata['streams'][1]['duration']
        with self.assertRaises(AppError):
            self.validate()

    def test_timestamp_duration_is_accepted_when_stream_duration_unavailable(self):
        audio = self.metadata['streams'][1]
        audio.update(duration='N/A', duration_ts=2160000, time_base='1/48000')
        self.assertTrue(self.validate()['passed'])

    def test_delayed_audio_start_is_rejected(self):
        self.metadata['streams'][1]['start_time'] = '.2'
        with self.assertRaisesRegex(AppError, 'streams'):
            self.validate()

    def test_requested_duration_is_exact_with_small_codec_tolerance(self):
        self.brief['requested_duration_seconds'] = 45.04
        self.assertTrue(self.validate()['passed'])
        self.brief['requested_duration_seconds'] = 44.9
        with self.assertRaisesRegex(AppError, 'tolerancia'):
            self.validate()

    def test_review_only_first_half_is_not_complete(self):
        self.review['audio']['ranges'][0]['end'] = 22.5
        self.assert_rejected('audio termina antes')

    def test_disjoint_review_intervals_must_cover_all_audio(self):
        a = self.review['audio']['ranges'][0]
        b = copy.deepcopy(a)
        a['end'] = 20
        b['start'] = 21
        self.review['audio']['ranges'].append(b)
        self.assert_rejected('falta un tramo')
        b['start'] = 20
        self.save()
        self.assertTrue(self.validate()['passed'])

    def test_sampled_visual_only_does_not_count_as_full_review(self):
        self.review['visual']['method'] = 'contact_sheet_only'
        self.assert_rejected('visual.*método')

    def test_all_scenes_need_start_middle_end_samples(self):
        self.review['visual']['scenes'][1]['samples'].pop(1)
        self.assert_rejected('inicio, medio o final')

    def test_subject_cropped_out_is_blocking(self):
        self.review['visual']['scenes'][1]['subject_visible'] = False
        self.assert_rejected('encuadre')

    def test_missing_or_changed_frame_artifact_is_blocking(self):
        frame = self.review['visual']['scenes'][1]['samples'][0]['evidence']
        (self.root / frame['path']).write_text('Changed frame', encoding='utf-8')
        self.assert_rejected('cambió la evidencia')

    def test_source_annotated_before_cannot_be_used_as_result(self):
        scene = self.plan['scenes'][-1]
        scene.update(source_role_id='antes', source_start=0)
        self.assert_rejected('antes no puede ser resultado')

    def test_original_range_cannot_be_both_before_and_result(self):
        self.plan['source_roles'][-1].update(source_start=0, source_end=15)
        self.assert_rejected('mismo material')

    def test_consumed_clip_range_must_fit_the_reviewed_original(self):
        self.plan['scenes'][-1]['speed'] = 2
        self.assert_rejected('fuera del material revisado')

    def test_changed_source_invalidates_material_annotation(self):
        (self.root / 'material/source.mp4').write_text('Replaced source', encoding='utf-8')
        self.assert_rejected('fuente documental')

    def test_reference_cannot_be_ignored_or_reduced_to_a_style_label(self):
        del self.plan['reference_applications']
        self.assert_rejected('aplicación concreta')

    def test_reference_needs_environment_lighting_adaptation(self):
        self.plan['reference_applications'][0]['lighting_adaptation'] = ''
        self.assert_rejected('adaptación de luz')

    def test_duplicate_reference_url_and_download_are_one_requirement(self):
        self.brief['reference_images'] = [{'path': 'references/ref.jpg', 'source_url': 'https://example.test/reference'}]
        self.assertEqual(self.validate()['reference_count'], 1)

    def test_no_reference_does_not_require_an_invented_reference(self):
        self.brief['references'] = []
        del self.plan['reference_applications']
        self.save()
        self.assertEqual(self.validate()['reference_count'], 0)

    def test_non_documentary_plan_does_not_require_before_after_roles(self):
        self.plan['visual_mode'] = 'recreation'
        self.qa['visual_mode'] = 'recreation'
        del self.plan['source_roles']
        self.save()
        self.assertTrue(self.validate()['passed'])

    def test_plan_cannot_skip_documentary_checks_by_relabeling_itself(self):
        self.plan['visual_mode'] = 'recreation'
        self.assert_rejected('documental.*contradictorio')

    def test_alias_for_same_original_cannot_hide_before_result_conflict(self):
        self.plan['sources']['alias'] = self.plan['sources']['clip']
        self.plan['source_roles'][-1].update(source='alias', source_start=0, source_end=15)
        self.assert_rejected('mismo material')

    def test_documentary_needs_no_ten_frozen_images(self):
        self.assertNotIn('images', self.qa)
        self.assertTrue(self.validate()['passed'])

    def test_before_photo_is_not_a_representative_transformation_thumbnail(self):
        self.review['visual']['thumbnail']['source_scene_id'] = 's1'
        self.assert_rejected('portada.*resultado')

    def test_changed_thumbnail_invalidates_its_review(self):
        (self.root / 'output/portada.png').write_text('Replacement thumbnail', encoding='utf-8')
        self.assert_rejected('cambió la evidencia.*portada')

    def test_thumbnail_must_be_actual_delivery_file_and_scene(self):
        self.review['visual']['thumbnail']['evidence']['path'] = 'review/other.png'
        self.assert_rejected('exactamente output/portada.png')
        self.review['visual']['thumbnail']['evidence']['path'] = 'output/portada.png'
        self.review['visual']['thumbnail']['source_scene_id'] = 'invented'
        self.assert_rejected('vinculada a una escena')

    def test_thumbnail_without_review_does_not_pass(self):
        del self.review['visual']['thumbnail']
        self.assert_rejected('revisión de portada')

    def test_shared_worker_fixture_is_valid(self):
        self.qa['visual_mode'] = 'recreation'
        self.metadata = install_delivery_review_fixture(self.root, self.qa, 45, self.brief)
        self.plan = json.loads((self.root / 'output/plan.json').read_text())
        self.assertTrue(self.validate()['passed'])

    def test_malformed_nested_evidence_returns_safe_app_error(self):
        self.review['visual']['scenes'][0]['scene_id'] = []
        self.assert_rejected('datos o archivos inválidos')

    def test_path_escape_and_nonfinite_times_fail_closed(self):
        original = copy.deepcopy(self.review)
        for bad_path in ('../outside.txt', '/absolute.txt', 'C:/outside.txt', 'nested\\file.txt'):
            with self.subTest(path=bad_path):
                self.review = copy.deepcopy(original)
                self.review['audio']['ranges'][0]['evidence']['path'] = bad_path
                self.assert_rejected('ruta relativa')
        for bad_time in (float('nan'), float('inf'), True, None):
            with self.subTest(time=bad_time):
                self.review = copy.deepcopy(original)
                self.review['audio']['ranges'][0]['start'] = bad_time
                self.assert_rejected('número finito')


if __name__ == '__main__':
    unittest.main()
