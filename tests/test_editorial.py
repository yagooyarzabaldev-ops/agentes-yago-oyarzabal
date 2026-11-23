import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from marketing.agents import Agents, BRIEF, EDITORIAL_STAGES, SHOTS, IMAGE_SHOTS, Workflow, validate, validate_script, duration_instructions, shot_schema
from marketing.config import AppError, Config
from marketing.media import render, verify_video
from marketing.store import Store, digest
from marketing.style import check_shots, load_style

ROOT = Path(__file__).resolve().parents[1]


def shot_plan():
    return {'summary': 'Cambio de sistema, ejemplo de prueba', 'shots': [
        {'start': i * 2, 'end': (i + 1) * 2, 'visual_id': f'system-{i}',
         'idea': f'Paso {i}', 'visual': f'Módulo de trabajo {i}',
         'asset_type': 'image' if i < 10 else 'native', 'image_id': f'original-{i}' if i < 10 else '',
         'layout': 'split' if i % 2 else 'full', 'palette': ['amber', 'violet', 'emerald'][i % 3],
         'motion': ['assembly', 'truck', 'particles', 'kinetic-type'][i % 4],
         'animation': 'El módulo se separa y conecta con la siguiente tarea',
         'transition': ['cut', 'fold', 'match', 'trace'][i % 4], 'aside_reason': ''}
        for i in range(30)]}


class EditorialAgents:
    def __init__(self):
        self.calls, self.contexts = [], []
        self.fail = None

    def run(self, role, context, schema):
        self.calls.append(role)
        self.contexts.append(copy.deepcopy(context))
        if self.fail == role:
            raise AppError('Interrupción de prueba')
        if role == '01-trend-hunter':
            return {'mode': 'evergreen', 'formats': [
                {'hook': 'Problema real', 'rationale': 'Contexto', 'original_sound': 'Original',
                 'visual_approach': 'Módulos'} for _ in range(5)]}
        if role == '02-guionista':
            return {'title': 'Cambiar cómo trabajamos', 'hook': '¿Dónde se traba?',
                    'segments': [{'spoken': '¿Dónde se traba?' if i == 0 else 'Probamos este cambio.',
                                  'screen': 'El sistema', 'seconds': 3} for i in range(20)],
                    'alternative_hooks': ['Uno', 'Dos', 'Tres'], 'claims_to_verify': [],
                    **({'duration_reason': ''} if 'duration_reason' in schema['properties'] else {})}
        if schema is SHOTS or schema is IMAGE_SHOTS:
            plan = shot_plan()
            if schema is SHOTS:
                for shot in plan['shots']:
                    shot.pop('asset_type'); shot.pop('image_id')
            return plan
        if role == '06-thumbnail-copy':
            return {'youtube_title': 'Cambiar el sistema', 'youtube_description': 'Un ejemplo',
                    'instagram_caption': 'Un ejemplo', 'hashtags': ['#IA'], 'first_comment': '¿Cómo lo hacés?',
                    'covers': ['El sistema', 'Menos pasos', 'Probar primero'], 'image_prompt': 'Módulos ámbar'}
        if role == '11-control-calidad':
            return {'summary': 'Plan contrastado', 'items': ['Render y revisión audiovisual pendientes.'],
                    'scope': 'plan_only', 'blocking_issues': []}
        if role == '07-analista':
            return {'changes': [], 'new_hook': 'Propuesta pendiente de prueba.'}
        return {'summary': 'Brief concreto', 'items': ['Entrega para el siguiente especialista']}


class EditorialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Config(ROOT, env={})
        self.config.runtime = Path(temp.name)
        self.store = Store(self.config.runtime)
        self.agents = EditorialAgents()
        self.workflow = Workflow(self.config, self.store, self.agents)

    def approved(self):
        job = self.store.create('Cambiar el sistema con IA')
        job = self.workflow.draft(job['id'])
        return self.workflow.approve(job['id'], digest(job['script'])[:16])

    def test_default_runs_manager_and_specialists_without_roulette(self):
        job = self.approved()
        result = self.workflow.produce(job['id'])
        self.assertEqual(result['video_format'], 'editorial')
        self.assertEqual(self.agents.calls, ['00-orquestador', '01-trend-hunter', '02-guionista'] +
                         [role for role, _ in EDITORIAL_STAGES])
        self.assertTrue(all(c['style']['id'] == 'infinite-process-editorial-v4' for c in self.agents.contexts))
        self.assertTrue(all(c['style']['format']['duration_seconds'] == [60, 75] for c in self.agents.contexts))
        self.assertIsNone(result['video'])
        self.assertEqual(result['plan_review']['export_review'], 'pending')
        self.assertEqual(result['plan_review']['planned_distinct_images'], 10)
        self.assertEqual(result['plan_review']['image_asset_review'], 'pending')
        handoff = json.loads((self.store.artifact_dir(result) / 'handoff-produccion.json').read_text(encoding='utf-8'))
        self.assertEqual(handoff['status'], 'plan_ready_render_pending')
        self.assertEqual(handoff['style_sha256'], result['style']['sha256'])

    def test_shared_story_reaches_every_stage_and_links_only_positive_overlaps(self):
        job = self.store.create('Mostrar un proceso con agentes')
        job['feedback'] = ['Misma identidad y nombres en toda la pieza.']
        self.store.save(job)
        job = self.workflow.draft(job['id'])
        self.workflow.approve(job['id'], digest(job['script'])[:16])
        result = self.workflow.produce(job['id'])
        for role, context in zip(self.agents.calls[3:], self.agents.contexts[3:]):
            self.assertEqual(context['idea'], job['idea'])
            self.assertEqual(context['feedback'], job['feedback'])
            self.assertEqual(context['shared_story']['script_sha256'], digest(job['script']))
            self.assertEqual(context['management_brief'], result['agents']['00-orquestador'])
            self.assertNotIn(role, context['previous_outputs'])
        motion = self.agents.contexts[self.agents.calls.index('13-motion')]['shared_story']
        self.assertEqual(motion['scenes'][0]['segment_ids'], ['segment-01'])
        self.assertEqual(motion['scenes'][1]['segment_ids'], ['segment-01', 'segment-02'])
        self.assertEqual(motion['scenes'][2]['segment_ids'], ['segment-02'])
        self.assertIn('semantic_review_pending', motion['scene_relation'])
        self.assertEqual(motion['clock'], 'planned_script_seconds_not_measured_media')
        exported = json.loads((self.store.artifact_dir(result) / 'continuidad-editorial.json').read_text(encoding='utf-8'))
        self.assertEqual(exported['untracked_stages'], [])
        self.assertEqual(exported['coherence_review']['status'], 'no_blockers_reported_in_plan')
        self.assertEqual(exported['coherence_review']['perceptual_review'], 'pending')

    def test_unchanged_complete_production_resumes_without_false_staleness(self):
        job = self.workflow.produce(self.approved()['id'])
        calls = list(self.agents.calls)
        resumed = self.workflow.produce(job['id'])
        self.assertEqual(self.agents.calls, calls)
        self.assertEqual(resumed['stage_receipts'], job['stage_receipts'])

    def test_changed_upstream_or_output_blocks_reuse_before_any_new_call(self):
        for change in ('feedback', 'voice', 'references', 'copy'):
            with self.subTest(change=change):
                job = self.workflow.produce(self.approved()['id'])
                approval = copy.deepcopy(job['approval'])
                if change == 'feedback':
                    job['feedback'].append('Cambiar la identidad de personajes.')
                else:
                    role = {'voice': '05-voz', 'references': '12-referencias', 'copy': '06-thumbnail-copy'}[change]
                    key = 'instagram_caption' if change == 'copy' else 'summary'
                    job['agents'][role][key] += ' Nueva versión.'
                self.store.save(job)
                calls = list(self.agents.calls)
                with self.assertRaisesRegex(AppError, 'desactualizada'):
                    self.workflow.produce(job['id'])
                self.assertEqual(self.agents.calls, calls)
                self.assertEqual(self.store.get(job['id'])['approval'], approval)
                self.assertEqual(self.store.get(job['id'])['agents'], job['agents'])
                self.assertEqual(self.store.get(job['id'])['state'], 'approved')
                self.assertEqual(self.store.get(job['id'])['coherence_review']['status'], 'stale_inputs')
                handoff = json.loads((self.store.artifact_dir(job) / 'handoff-produccion.json').read_text(encoding='utf-8'))
                self.assertEqual(handoff['status'], 'plan_blocked')

    def test_legacy_editorial_without_format_keeps_editorial_context(self):
        job = self.approved()
        job.pop('video_format')
        self.store.save(job)
        produced = self.workflow.produce(job['id'])
        self.assertNotIn('03-roulette-master', produced['agents'])
        self.assertTrue(all(context['video_format'] == 'editorial' for context in self.agents.contexts))

    def test_brand_change_cannot_mix_new_stages_with_cached_identity(self):
        job = self.approved()
        self.agents.fail = '10-musica'
        with self.assertRaises(AppError):
            self.workflow.produce(job['id'])
        self.agents.fail = None
        calls = list(self.agents.calls)
        changed_brand = {**self.config.brand(), 'tone': 'Otra identidad editorial'}
        with patch.object(self.config, 'brand', return_value=changed_brand):
            with self.assertRaisesRegex(AppError, 'desactualizada'):
                self.workflow.produce(job['id'])
        self.assertEqual(self.agents.calls, calls)
        original = self.config.brand()
        contexts = self.agents.contexts[3:]
        self.assertTrue(all(context['brand'] == original for context in contexts))

    def test_quality_blocker_preserves_report_and_does_not_close_plan(self):
        job = self.approved()
        original = self.agents.run
        issue = {'scene_id': 'scene-02', 'issue': 'La imagen cambia la identidad del personaje.',
                 'owner': '04-director-visual', 'impact': 'Rompe la continuidad con la captura.'}
        def run(role, context, schema):
            result = original(role, context, schema)
            if role == '11-control-calidad':
                result['blocking_issues'] = [issue]
            return result
        with patch.object(self.agents, 'run', side_effect=run):
            with self.assertRaisesRegex(AppError, 'bloqueantes de coherencia'):
                self.workflow.produce(job['id'])
        saved = self.store.get(job['id'])
        self.assertEqual(saved['state'], 'approved')
        self.assertEqual(saved['approval'], job['approval'])
        self.assertEqual(saved['coherence_review']['blocking_issues'], [issue])
        handoff = json.loads((self.store.artifact_dir(saved) / 'handoff-produccion.json').read_text(encoding='utf-8'))
        self.assertEqual(handoff['status'], 'plan_blocked')
        calls = list(self.agents.calls)
        with self.assertRaisesRegex(AppError, 'bloqueantes de coherencia'):
            self.workflow.produce(job['id'])
        self.assertEqual(self.agents.calls, calls)

    def test_legacy_results_are_not_retroactively_certified(self):
        job = self.workflow.produce(self.approved()['id'])
        job.pop('stage_receipts')
        job['agents']['11-control-calidad'] = {'summary': 'Plan histórico', 'items': []}
        self.store.save(job)
        calls = list(self.agents.calls)
        resumed = self.workflow.produce(job['id'])
        self.assertEqual(self.agents.calls, calls)
        self.assertNotIn('stage_receipts', resumed)
        self.assertEqual(resumed['coherence_review']['status'], 'legacy_review_pending')

    def test_analyst_receives_story_version_and_pinned_style(self):
        job = self.workflow.produce(self.approved()['id'])
        self.workflow.analyze(job['id'], {'retencion_3s': 70, 'retencion_50pct': 30, 'comentarios': 2, 'compartidos': 1})
        context = self.agents.contexts[-1]
        self.assertEqual(context['shared_story']['script_sha256'], digest(job['script']))
        self.assertEqual(context['style'], job['style']['profile'])
        self.assertIsNone(context['video'])

    def test_failed_stage_resumes_without_repeating_completed_agents(self):
        job = self.approved()
        self.agents.fail = '10-musica'
        with self.assertRaises(AppError):
            self.workflow.produce(job['id'])
        self.assertEqual(self.store.get(job['id'])['state'], 'approved')
        self.agents.fail = None
        self.workflow.produce(job['id'])
        self.assertEqual(self.agents.calls.count('09-montaje'), 1)
        self.assertEqual(self.agents.calls.count('10-musica'), 2)

    def test_profile_is_pinned_and_tampering_rejected(self):
        job = self.approved()
        with patch('marketing.style.load_style', side_effect=AssertionError('No recargar perfil')):
            self.workflow.produce(job['id'])
        job = self.store.get(job['id'])
        job['style']['profile']['music']['source_start_seconds'] = 40
        self.store.save(job)
        with self.assertRaisesRegex(AppError, 'perfil de estilo'):
            self.workflow.produce(job['id'])

    def test_pinned_music_is_preserved_when_the_global_default_changes(self):
        previous = load_style(ROOT)
        previous.update(id='infinite-process-editorial-v3', version=3)
        previous['music'] = {'genre': 'Chicago house minimal', 'bpm': 122, 'bass_line': False}
        job = self.store.create('Pieza fijada antes de elegir el track propio')
        job['style'] = {'profile': previous, 'sha256': digest(previous)}
        self.store.save(job)
        drafted = self.workflow.draft(job['id'])
        self.workflow.approve(job['id'], digest(drafted['script'])[:16])
        produced = self.workflow.produce(job['id'])
        self.assertEqual(produced['style']['sha256'], digest(previous))
        music_context = next(context for role, context in zip(self.agents.calls, self.agents.contexts)
                             if role == '10-musica')
        self.assertEqual(music_context['style']['music'], previous['music'])
        self.assertNotIn('asset_path', music_context['style']['music'])

    def test_resume_rechecks_a_modified_plan(self):
        job = self.workflow.produce(self.approved()['id'])
        job['agents']['04-director-visual']['shots'][1]['start'] = 1
        self.store.save(job)
        with self.assertRaises(AppError):
            self.workflow.produce(job['id'])

    def test_editorial_cannot_accidentally_render_old_roulette(self):
        job = self.approved()
        with self.assertRaisesRegex(AppError, 'histórica'):
            render(self.config, self.store, job['id'])

    def test_approved_duration_is_accepted_and_out_of_range_rejected(self):
        info = {'width': 1080, 'height': 1920, 'video_codec': 'h264', 'audio_codec': 'aac',
                'seconds': 67.1, 'fps': 30, 'bytes': 45294969}
        with patch('marketing.media.video_info', return_value=info):
            self.assertEqual(verify_video('fixture.mp4')['seconds'], 67.1)
            for duration in (20, 30, 75, 120, 180):
                info['seconds'] = duration
                self.assertEqual(verify_video('fixture.mp4')['seconds'], duration)
            for duration in (19, 180.1):
                info['seconds'] = duration
                with self.assertRaises(AppError):
                    verify_video('fixture.mp4')

    def test_provider_receives_editorial_policy_and_style(self):
        class Http:
            def json(inner, method, url, **kwargs):
                inner.data = kwargs['data']
                return {'status': 'completed', 'output': [{'type': 'message', 'content': [
                    {'type': 'output_text', 'text': '{"summary":"Brief","items":[]}'}]}]}
        http = Http()
        Agents(Config(ROOT, env={'OPENAI_API_KEY': 'test-placeholder'}), http).run(
            '00-orquestador', {'brand': {'tone': 'Marca compartida por esta ejecución'}}, BRIEF)
        data = json.loads(http.data['input'])
        self.assertEqual(data['brand'], {'tone': 'Marca compartida por esta ejecución'})
        self.assertEqual(data['style']['music']['mode'], 'user_track')
        self.assertEqual(data['style']['music']['source_start_seconds'], 0)
        self.assertFalse(data['style']['music']['loop'])
        self.assertTrue(data['style']['music']['sidechain']['enabled'])
        self.assertIn('60 a 75', http.data['instructions'])
        self.assertIn('duration_reason', http.data['instructions'])
        self.assertIn('al menos 10 imágenes de origen distintas', http.data['instructions'])
        self.assertIn('mismo image_id', http.data['instructions'])
        self.assertNotIn('El cierre dice:', http.data['instructions'])
        self.assertIn('Un solo hilo conductor', http.data['instructions'])
        self.assertIn('CONTRATO DEL ROL', http.data['instructions'])

    def test_bad_plans_are_blocked_before_motion_and_mix(self):
        mutations = {
            'always_camera': lambda s: [x.update(layout='split') for x in s],
            'repeated_images': lambda s: [x.update(visual_id=f'image-{i % 3}') for i, x in enumerate(s)],
            'single_palette': lambda s: [x.update(palette='violet') for x in s],
            'single_motion': lambda s: [x.update(motion='push') for x in s],
            'single_transition': lambda s: [x.update(transition='cut') for x in s],
            'gap': lambda s: s[4].update(start=8.5),
            'short_timeline': lambda s: s.pop(),
            'unmotivated_bw': lambda s: s[1].update(layout='split_bw'),
            'nine_images': lambda s: s[9].update(asset_type='native', image_id=''),
        }
        for reason, mutate in mutations.items():
            with self.subTest(reason=reason):
                plan = shot_plan()
                mutate(plan['shots'])
                with patch.object(self.agents, 'run', wraps=self.agents.run) as run:
                    original = self.agents.run
                    run.side_effect = lambda role, context, schema: plan if schema is SHOTS or schema is IMAGE_SHOTS else EditorialAgents.run(self.agents, role, context, schema)
                    job = self.approved()
                    before = len(self.agents.calls)
                    with self.assertRaises(AppError):
                        self.workflow.produce(job['id'])
                    self.assertNotIn('13-motion', self.agents.calls[before:])
                    self.assertEqual(self.store.get(job['id'])['state'], 'approved')

    def test_example_plan_meets_style_contract(self):
        validate(shot_plan(), IMAGE_SHOTS)
        report = check_shots(shot_plan(), 60, load_style(ROOT))
        self.assertEqual(report['camera_fraction'], 0.5)
        self.assertEqual(report['unique_visual_fraction'], 1)
        self.assertEqual(report['planned_distinct_images'], 10)

    def test_nine_images_plus_native_motion_do_not_meet_the_minimum(self):
        plan = shot_plan()
        plan['shots'][9].update(asset_type='native', image_id='')
        validate(plan, IMAGE_SHOTS)
        with self.assertRaisesRegex(AppError, 'al menos 10.*declara 9'):
            check_shots(plan, 60, load_style(ROOT))

    def test_crop_zoom_and_color_variants_keep_the_original_image_identity(self):
        plan = shot_plan()
        for index, variation in [(9, 'recorte'), (10, 'zoom'), (11, 'cambio de color')]:
            plan['shots'][index].update(asset_type='image', image_id=' ORIGINAL-0 ',
                                       visual_id=f'variant-{index}', visual=variation)
        validate(plan, IMAGE_SHOTS)
        with self.assertRaisesRegex(AppError, 'declara 9'):
            check_shots(plan, 60, load_style(ROOT))

    def test_native_animation_cannot_smuggle_an_image_identity(self):
        plan = shot_plan()
        plan['shots'][10]['image_id'] = 'native-graph'
        with self.assertRaisesRegex(AppError, 'motion nativo no cuenta'):
            check_shots(plan, 60, load_style(ROOT))

    def test_pinned_v2_plan_keeps_its_schema_without_new_image_fields(self):
        style = load_style(ROOT)
        style.update(id='infinite-process-editorial-v2', version=2)
        style['visuals'].pop('minimum_distinct_images')
        style['visuals'].pop('image_count_rule')
        job = self.store.create('Plan anterior al mínimo de imágenes')
        job['style'] = {'profile': style, 'sha256': digest(style)}
        self.store.save(job)
        drafted = self.workflow.draft(job['id'])
        self.workflow.approve(job['id'], digest(drafted['script'])[:16])
        produced = self.workflow.produce(job['id'])
        self.assertIs(shot_schema(style), SHOTS)
        self.assertEqual(produced['style']['sha256'], digest(style))
        self.assertNotIn('image_id', produced['agents']['04-director-visual']['shots'][0])
        self.assertIsNone(produced['plan_review']['planned_distinct_images'])
        resumed = self.workflow.produce(job['id'])
        self.assertEqual(resumed['style']['profile']['version'], 2)

    def timed_script(self, seconds, reason=''):
        count = 12 if seconds <= 75 else 30
        segment_seconds, remainder = divmod(seconds - 2, count - 1)
        durations = [2] + [segment_seconds + (1 if i < remainder else 0) for i in range(count - 1)]
        return {'title': 'Duración por contenido', 'hook': 'Mirá este proceso.',
                'segments': [{'spoken': 'Mirá este proceso.', 'screen': 'Un paso concreto', 'seconds': value} for value in durations],
                'alternative_hooks': ['Uno', 'Dos', 'Tres'], 'claims_to_verify': [], 'duration_reason': reason}

    def test_base_duration_needs_no_exception_reason(self):
        for seconds in (60, 67, 75):
            with self.subTest(seconds=seconds):
                validate_script(self.timed_script(seconds), style=load_style(ROOT))

    def test_adjustments_require_a_reason_and_stay_within_allowed_range(self):
        for seconds in (20, 35, 45, 76, 90, 120, 180):
            with self.subTest(seconds=seconds):
                with self.assertRaisesRegex(AppError, 'justificar'):
                    validate_script(self.timed_script(seconds, '  '), style=load_style(ROOT))
                validate_script(self.timed_script(seconds, 'La cantidad de pasos del ejemplo define esta duración.'), style=load_style(ROOT))
        for seconds in (19, 181):
            with self.subTest(seconds=seconds), self.assertRaises(AppError):
                validate_script(self.timed_script(seconds, 'Un motivo no habilita cualquier duración.'), style=load_style(ROOT))

    def test_short_and_long_content_reach_production_with_recorded_duration(self):
        original_run = self.agents.run
        for seconds, reason in [(30, 'Una sola corrección de configuración y su resultado.'),
                                (120, 'Demostrar tres pasos completos de integración con su comprobación.')]:
            with self.subTest(seconds=seconds):
                def run(role, context, schema):
                    if role == '02-guionista':
                        return self.timed_script(seconds, reason)
                    if schema is SHOTS or schema is IMAGE_SHOTS:
                        plan = shot_plan()
                        plan['shots'] = [dict(copy.deepcopy(plan['shots'][i % 30]),
                                             start=i * 2, end=(i + 1) * 2, visual_id=f'visual-{i}')
                                         for i in range(seconds // 2)]
                        return plan
                    return original_run(role, context, schema)
                with patch.object(self.agents, 'run', side_effect=run):
                    job = self.workflow.produce(self.approved()['id'])
                exported = self.store.artifact_dir(job)
                handoff = json.loads((exported / 'handoff-produccion.json').read_text(encoding='utf-8'))
                self.assertEqual(handoff['duration_seconds'], seconds)
                self.assertEqual(handoff['duration_reason'], reason)
                self.assertEqual(job['agents']['04-director-visual']['shots'][-1]['end'], seconds)
                self.assertIn(reason, (exported / 'produccion.md').read_text(encoding='utf-8'))

    def test_existing_v1_work_keeps_its_duration_contract(self):
        style = load_style(ROOT)
        style.update(id='infinite-process-editorial-v1', version=1)
        style['format']['duration_seconds'] = [60, 90]
        style.pop('duration_policy')
        style['visuals'].pop('minimum_distinct_images')
        style['visuals'].pop('image_count_rule')
        script = self.timed_script(85)
        script.pop('duration_reason')
        job = self.store.create('Trabajo iniciado con el perfil anterior')
        job['style'] = {'profile': style, 'sha256': digest(style)}
        self.store.save(job)
        original_run = self.agents.run
        def run(role, context, schema):
            if role == '02-guionista':
                self.assertNotIn('duration_reason', schema['properties'])
                self.assertIn('60 a 90', duration_instructions(context['style']))
                return script
            return original_run(role, context, schema)
        with patch.object(self.agents, 'run', side_effect=run):
            drafted = self.workflow.draft(job['id'])
        self.assertEqual(drafted['style']['sha256'], digest(style))
        self.assertEqual(sum(s['seconds'] for s in drafted['script']['segments']), 85)


if __name__ == '__main__':
    unittest.main()
