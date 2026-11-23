"""Shared editorial context and provenance; never a semantic or perceptual verdict."""
from __future__ import annotations

from .config import AppError
from .store import digest
from .style import video_format

CONTRACT_PATH = 'production/COORDINACION-EDITORIAL.md'


def common_contract(root):
    try:
        return (root / CONTRACT_PATH).read_text(encoding='utf-8-sig')
    except OSError:
        raise AppError('Falta el contrato común de coordinación editorial.') from None


def shared_story(job, outputs=None):
    outputs = job.get('agents', {}) if outputs is None else outputs
    script = job.get('script')
    segments, cursor = [], 0.0
    for index, segment in enumerate((script or {}).get('segments', []), 1):
        end = cursor + segment['seconds']
        segments.append({'id': f'segment-{index:02d}', 'start': cursor, 'end': end,
                         'spoken': segment['spoken'], 'screen': segment['screen']})
        cursor = end
    scenes = []
    for index, shot in enumerate(outputs.get('04-director-visual', {}).get('shots', []), 1):
        scenes.append({'id': f'scene-{index:02d}', 'start': shot['start'], 'end': shot['end'],
                       'visual_id': shot['visual_id'], 'image_id': shot.get('image_id'),
                       'idea': shot['idea'], 'animation': shot['animation'],
                       'segment_ids': [s['id'] for s in segments
                                       if min(s['end'], shot['end']) - max(s['start'], shot['start']) > 1e-7]})
    return {'schema_version': 1, 'idea': job.get('idea', ''), 'feedback': list(job.get('feedback', [])),
            'management_brief': outputs.get('00-orquestador'),
            'script_sha256': digest(script) if script else None,
            'style_sha256': job.get('style', {}).get('sha256'),
            'clock': 'planned_script_seconds_not_measured_media', 'duration_seconds': cursor,
            'segments': segments, 'scenes': scenes,
            'scene_relation': 'positive_time_overlap_only_semantic_review_pending',
            'export_review': 'pending'}


def stage_context(job, style, roles, brand):
    # Later stages and the current role must never enter a cached stage's inputs.
    outputs = {role: job['agents'][role] for role in roles if role in job['agents']}
    return {'idea': job['idea'], 'feedback': list(job['feedback']), 'brand': brand,
            'management_brief': outputs.get('00-orquestador'),
            'approved_script': job['script'], 'previous_outputs': outputs,
            '_office_job_id': job['id'], 'style': style,
            'video_format': video_format(job),
            'shared_story': shared_story(job, outputs)}


def stage_inputs(root, role, context):
    return {'context_sha256': digest(context),
            'role_contract_sha256': digest((root / 'agents' / (role + '.md')).read_text(encoding='utf-8-sig')),
            'common_contract_sha256': digest(common_contract(root))}


def check_cached_stage(job, role, inputs):
    receipt = job.get('stage_receipts', {}).get(role)
    if receipt is None:
        return False  # Legacy output, not retrospectively certified.
    if receipt.get('inputs') != inputs or receipt.get('output_sha256') != digest(job['agents'][role]):
        raise AppError(f'La entrega de {role} está desactualizada: cambió su base o su resultado. '
                       'Gerencia debe revisar esa etapa y sus dependencias antes de continuar; '
                       'no se reutilizará ni se sobrescribirá automáticamente.')
    return True
