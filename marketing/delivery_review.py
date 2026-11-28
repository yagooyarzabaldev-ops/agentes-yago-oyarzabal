"""Validate recorded export reviews; never manufacture perceptual approval.

Call after independently probing AND decoding both export streams. ``metadata``
is the host's ffprobe result, not model-written QA. ``qa.delivery_review`` is a
{path, sha256} reference to a local JSON document with schema_version=1,
video_sha256 and plan_sha256 (the bytes of output/plan.json).

That document has ``visual`` and ``audio`` records: status="performed", method,
reviewer, and ranges=[{start,end,observation,evidence:{path,sha256}}]. Ranges must
cover the entire export. Visual methods are human_visual/model_vision; audio
methods are human_listening/audio_model. ASR, levels and sampled-only reviews
are not listening or full playback. Each visual.scenes entry has scene_id,
samples=[{time,evidence:{path,sha256}}] at start/middle/end, subject_visible=true,
and framing_observation. Evidence is a real local artifact, not a flag/string.
Visual.thumbnail contains evidence={path:"output/portada.png",sha256},
observation, representative=true and source_scene_id. A before/after story
must select a result scene as its thumbnail, never a before scene.

Documentary plans use sources={id:relative_path}, source_roles=[{id,source,
source_sha256,role,source_start,source_end,observation,evidence:{path,sha256}}].
Each scene has id,start,end,source,source_start,speed,role,source_role_id. A still
has an annotated source interval [0,0]; video consumption must fit its reviewed
source interval. Role labels are editorial observations, not inferred from a
filename. The same source interval cannot be both antes and resultado.

When references were supplied, plan.reference_applications contains one entry
per reference URL (or image path without a URL): reference, scene_ids,
decisions, lighting_adaptation, evidence={path,sha256}.

This gate proves artifact integrity, temporal coverage and declared review
consistency. It cannot prove the honesty of a reviewer or infer semantics from
pixels. A producer must leave a missing review pending, never fabricate it to
pass validation. This module performs no playback, ASR, network call or write.
"""
from __future__ import annotations

import json
import math
import re
from fractions import Fraction
from pathlib import Path, PurePosixPath

from .config import AppError
from .store import file_digest


def _fail(message):
    raise AppError('Revisión de entrega: ' + message)


def _number(value, name):
    if isinstance(value, bool):
        _fail(f'{name} debe ser un número finito.')
    try:
        result = float(value)
    except (ValueError, TypeError):
        _fail(f'{name} debe ser un número finito.')
    if not math.isfinite(result):
        _fail(f'{name} debe ser un número finito.')
    return result


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        _fail(f'falta {name}.')
    return value.strip()


def _mapping(value, name):
    if not isinstance(value, dict):
        _fail(f'falta {name} estructurado.')
    return value


def _items(value, name):
    if not isinstance(value, list) or not value:
        _fail(f'falta {name}.')
    return value


class _Artifacts:
    def __init__(self, workspace):
        self.root = Path(workspace).resolve()
        self.digests = {}

    def path(self, relative):
        if (not isinstance(relative, str) or not relative or '\\' in relative
                or ':' in relative or PurePosixPath(relative).is_absolute()
                or '..' in PurePosixPath(relative).parts):
            _fail('la evidencia debe usar una ruta relativa dentro del pedido.')
        path = self.root / relative
        if any(parent.is_symlink() for parent in (path, *path.parents) if parent != self.root):
            _fail('la evidencia no puede usar enlaces simbólicos.')
        try:
            path.resolve().relative_to(self.root)
        except ValueError:
            _fail('la evidencia sale de la carpeta del pedido.')
        if not path.is_file() or not path.stat().st_size:
            _fail(f'falta el archivo de evidencia {relative}.')
        return path

    def verify(self, ref, name):
        ref = _mapping(ref, name)
        sha = ref.get('sha256')
        if not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha):
            _fail(f'falta la huella SHA256 válida de {name}.')
        path = self.path(ref.get('path'))
        if path not in self.digests:
            self.digests[path] = file_digest(path)
        if sha != self.digests[path]:
            _fail(f'cambió la evidencia de {name}.')
        return path

    def read(self, path):
        try:
            result = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, UnicodeError):
            _fail('el documento de revisión no es JSON válido.')
        return _mapping(result, 'documento JSON')


def stream_timing(stream, name):
    start = _number(stream.get('start_time'), f'inicio del stream {name}')
    duration = stream.get('duration')
    if duration in (None, 'N/A'):
        try:
            duration = _number(stream.get('duration_ts'), 'duration_ts') * float(Fraction(stream['time_base']))
        except (ValueError, TypeError, KeyError, ZeroDivisionError):
            _fail(f'falta duración medida del stream {name}.')
    duration = _number(duration, f'duración del stream {name}')
    if duration <= 0:
        _fail(f'el stream {name} está vacío.')
    return start, duration


def _coverage(intervals, duration, tolerance, name):
    cursor = 0.0
    for start, end in sorted(intervals):
        if start < 0 or end <= start or end > duration + tolerance:
            _fail(f'rango temporal inválido en {name}.')
        if start > cursor + tolerance:
            _fail(f'{name} no cubre todo el export; falta un tramo desde {cursor:.3f}s.')
        cursor = max(cursor, end)
    if cursor < duration - tolerance:
        _fail(f'{name} termina antes del export ({cursor:.3f}s).')


def _review(record, kind, duration, tolerance, artifacts):
    record = _mapping(record, f'revisión {kind}')
    methods = {'visual': {'human_visual', 'model_vision'}, 'audio': {'human_listening', 'audio_model'}}
    if record.get('status') != 'performed' or record.get('method') not in methods[kind]:
        _fail(f'la revisión {kind} está pendiente o usa un método que no acredita percepción.')
    _text(record.get('reviewer'), f'responsable de revisión {kind}')
    intervals = []
    for row in _items(record.get('ranges'), f'rangos de revisión {kind}'):
        row = _mapping(row, f'rango {kind}')
        _text(row.get('observation'), f'observación {kind}')
        artifacts.verify(row.get('evidence'), f'observación {kind}')
        intervals.append((_number(row.get('start'), 'inicio de revisión'), _number(row.get('end'), 'fin de revisión')))
    _coverage(intervals, duration, tolerance, f'revisión {kind}')
    return record


def _scenes(plan, visual, duration, tolerance, artifacts):
    scenes = _items(plan.get('scenes'), 'escenas del plan')
    by_id, intervals = {}, []
    for scene in scenes:
        scene = _mapping(scene, 'escena')
        key = _text(scene.get('id'), 'ID de escena')
        if key in by_id:
            _fail('hay IDs de escena duplicados.')
        a, b = _number(scene.get('start'), 'inicio de escena'), _number(scene.get('end'), 'fin de escena')
        by_id[key] = scene
        intervals.append((a, b))
    _coverage(intervals, duration, tolerance, 'plan de escenas')
    reviewed = set()
    for row in _items(visual.get('scenes'), 'muestras visuales por escena'):
        row = _mapping(row, 'revisión de escena')
        key = row.get('scene_id')
        if key not in by_id or key in reviewed:
            _fail('la revisión contiene una escena desconocida o repetida.')
        reviewed.add(key)
        scene = by_id[key]
        a, b = float(scene['start']), float(scene['end'])
        if row.get('subject_visible') is not True:
            _fail(f'el encuadre no conserva al sujeto en {key}.')
        _text(row.get('framing_observation'), f'observación de encuadre {key}')
        times = []
        for sample in _items(row.get('samples'), f'fotogramas de {key}'):
            sample = _mapping(sample, 'fotograma')
            time = _number(sample.get('time'), 'tiempo de fotograma')
            if not a <= time < b:
                _fail(f'el fotograma de {key} está fuera de su escena.')
            artifacts.verify(sample.get('evidence'), f'fotograma de {key}')
            times.append(time)
        if len(times) < 3 or any(not any(abs(t - target) <= tolerance + 1e-9 for t in times) for target in (a, (a + b) / 2, b)):
            _fail(f'faltan muestras de inicio, medio o final de {key}.')
    if reviewed != set(by_id):
        _fail('faltan escenas en la inspección visual.')
    return by_id


def _documentary(plan, qa, scenes, artifacts):
    declared_modes = {plan.get('visual_mode'), qa.get('visual_mode')}
    if 'documentary' not in declared_modes:
        return
    if any(mode not in (None, 'documentary') for mode in declared_modes):
        _fail('el modo documental del plan y QA es contradictorio.')
    sources = _mapping(plan.get('sources'), 'fuentes documentales')
    roles = {}
    for role in _items(plan.get('source_roles'), 'roles verificados del material'):
        role = _mapping(role, 'rol del material')
        key = _text(role.get('id'), 'ID de rol')
        if key in roles or role.get('source') not in sources:
            _fail('rol duplicado o sin fuente documental.')
        _text(role.get('role'), 'etapa del material')
        _text(role.get('observation'), 'observación de fuente')
        artifacts.verify({'path': sources[role['source']], 'sha256': role.get('source_sha256')}, 'fuente documental')
        artifacts.verify(role.get('evidence'), 'revisión del material original')
        a, b = _number(role.get('source_start'), 'inicio original'), _number(role.get('source_end'), 'fin original')
        if a < 0 or b < a:
            _fail('intervalo original inválido.')
        for previous in roles.values():
            if (previous['source_sha256'] == role['source_sha256']
                    and {previous['role'].strip().casefold(), role['role'].strip().casefold()} == {'antes', 'resultado'}
                    and (max(a, previous['source_start']) < min(b, previous['source_end'])
                         or a == b == previous['source_start'] == previous['source_end'])):
                _fail('el mismo material aparece como antes y resultado.')
        roles[key] = dict(role, source_start=a, source_end=b)
    for key, scene in scenes.items():
        role = roles.get(scene.get('source_role_id'))
        if not role or role['source'] != scene.get('source') or role['role'] != scene.get('role'):
            _fail(f'la etapa de {key} contradice la fuente verificada; antes no puede ser resultado.')
        start = _number(scene.get('source_start'), 'entrada original de escena')
        speed = _number(scene.get('speed'), 'velocidad de escena')
        if speed < 0:
            _fail('velocidad original inválida.')
        still = role['source_start'] == role['source_end']
        end = start if still else start + (float(scene['end']) - float(scene['start'])) * speed
        if start < role['source_start'] - 1e-6 or end > role['source_end'] + 1e-6:
            _fail(f'{key} usa un intervalo fuera del material revisado.')


def _references(brief, plan, scenes, artifacts):
    required = set()
    for ref in brief.get('references', []) + brief.get('reference_images', []):
        if isinstance(ref, dict):
            key = ref.get('url') or ref.get('source_url') or ref.get('path')
            if key:
                required.add(key)
    if not required:
        return 0
    checked = set()
    for entry in _items(plan.get('reference_applications'), 'aplicación concreta de referencias'):
        entry = _mapping(entry, 'aplicación de referencia')
        key = entry.get('reference')
        if key not in required or key in checked:
            _fail('referencia aplicada desconocida o duplicada.')
        selected = _items(entry.get('scene_ids'), 'escenas de la referencia')
        if any(scene not in scenes for scene in selected):
            _fail('la referencia apunta a una escena inexistente.')
        _text(entry.get('decisions'), 'decisiones visuales concretas de la referencia')
        _text(entry.get('lighting_adaptation'), 'adaptación de luz y ambiente al material')
        artifacts.verify(entry.get('evidence'), 'aplicación de referencia')
        checked.add(key)
    if checked != required:
        _fail('hay referencias solicitadas sin aplicación revisada.')
    return len(checked)


def _thumbnail(visual, scenes, artifacts):
    thumbnail = _mapping(visual.get('thumbnail'), 'revisión de portada')
    evidence = _mapping(thumbnail.get('evidence'), 'archivo de portada')
    if evidence.get('path') != 'output/portada.png':
        _fail('la portada revisada debe ser exactamente output/portada.png.')
    artifacts.verify(evidence, 'portada representativa')
    if thumbnail.get('representative') is not True:
        _fail('la portada no representa el reel.')
    _text(thumbnail.get('observation'), 'juicio de portada representativa')
    scene = scenes.get(thumbnail.get('source_scene_id'))
    if not scene:
        _fail('la portada no está vinculada a una escena del reel.')
    roles = {str(row.get('role', '')).strip().casefold() for row in scenes.values()}
    if {'antes', 'resultado'} <= roles and str(scene.get('role', '')).strip().casefold() != 'resultado':
        _fail('la portada de una transformación debe mostrar el resultado, no el antes.')
    return evidence['sha256']


def _validate_delivery_review(workspace, brief, qa, plan, metadata, video_sha256):
    for value, name in ((brief, 'brief'), (qa, 'QA'), (plan, 'plan'), (metadata, 'metadata')):
        _mapping(value, name)
    if qa.get('video_sha256') != video_sha256 or not re.fullmatch(r'[0-9a-f]{64}', str(video_sha256)):
        _fail('la huella del export no coincide con QA.')
    streams = _items(metadata.get('streams'), 'streams medidos')
    selected = {}
    for kind in ('video', 'audio'):
        candidates = [s for s in streams if isinstance(s, dict) and s.get('codec_type') == kind]
        if len(candidates) != 1:
            _fail(f'se requiere un stream {kind} medido e inequívoco.')
        selected[kind] = candidates[0]
    try:
        fps = float(Fraction(selected['video']['avg_frame_rate']))
    except (ValueError, TypeError, KeyError, ZeroDivisionError):
        _fail('falta una tasa de cuadros válida.')
    if not math.isfinite(fps) or fps <= 0:
        _fail('falta una tasa de cuadros válida.')
    tolerance = max(1 / fps, .05)
    video_start, duration = stream_timing(selected['video'], 'video')
    audio_start, audio_duration = stream_timing(selected['audio'], 'audio')
    container = _number(_mapping(metadata.get('format'), 'formato').get('duration'), 'duración del contenedor')
    target = brief.get('requested_duration_seconds')
    if target is not None and abs(duration - _number(target, 'duración solicitada')) > tolerance + 1e-9:
        _fail('la duración no respeta el pedido a tolerancia de un cuadro/50 ms.')
    if (abs(video_start) > tolerance or abs(audio_start) > tolerance
            or abs(audio_duration - duration) > tolerance + 1e-9
            or abs(audio_start + audio_duration - duration) > tolerance + 1e-9
            or abs(container - duration) > tolerance + 1e-9):
        _fail('los streams de audio y video no cubren completos el mismo export.')
    artifacts = _Artifacts(workspace)
    review_path = artifacts.verify(qa.get('delivery_review'), 'documento de revisión')
    review = artifacts.read(review_path)
    plan_path = artifacts.path('output/plan.json')
    if artifacts.read(plan_path) != plan:
        _fail('el plan recibido no corresponde al archivo revisado.')
    if (type(review.get('schema_version')) is not int or review.get('schema_version') != 1 or review.get('video_sha256') != video_sha256
            or review.get('plan_sha256') != file_digest(plan_path)):
        _fail('la revisión pertenece a otro export o a otro plan.')
    visual = _review(review.get('visual'), 'visual', duration, tolerance, artifacts)
    _review(review.get('audio'), 'audio', duration, tolerance, artifacts)
    scenes = _scenes(plan, visual, duration, tolerance, artifacts)
    _documentary(plan, qa, scenes, artifacts)
    references_checked = _references(brief, plan, scenes, artifacts)
    thumbnail_sha256 = _thumbnail(visual, scenes, artifacts)
    return {'gate_version': 1, 'passed': True, 'video_sha256': video_sha256,
            'video_duration_seconds': duration, 'audio_duration_seconds': audio_duration,
            'visual_review': 'performed', 'listening_review': 'performed',
            'review_sha256': qa['delivery_review']['sha256'], 'scene_count': len(scenes),
            'references_checked': True, 'reference_count': references_checked,
            'thumbnail_sha256': thumbnail_sha256, 'thumbnail_review': 'performed'}


def validate_delivery_review(workspace, brief, qa, plan, metadata, video_sha256):
    """Fail closed on missing/stale/incomplete evidence; return gate receipt.

    Caller must supply independently obtained metadata and exact export hash,
    and decode both streams fully. This validates no universal voice percentage:
    requested narration coverage belongs to the approved EDL and audio review.
    """
    try:
        return _validate_delivery_review(workspace, brief, qa, plan, metadata, video_sha256)
    except (OSError, TypeError, KeyError, ValueError, OverflowError):
        _fail('hay datos o archivos inválidos en la evidencia estructurada.')
