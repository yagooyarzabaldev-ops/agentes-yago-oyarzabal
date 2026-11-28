"""Trusted, offline CPU narrator. Client input contains text only, never executable paths.

Host API: generate_narration(root, workspace, should_stop=None).
Private config: runtime/narrator.private.json. Incomplete attempts never auto-retry.
"""
from __future__ import annotations

import argparse
import array
import contextlib
import hashlib
import importlib.util
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from marketing.config import AppError
from marketing.store import file_digest, now, write_json

PROFILE_ID = 'lito-acosta-narrator-v15'
TIMEOUT_SECONDS = 1800
SAFE_ID = re.compile(r'^[A-Za-z0-9_-]{1,48}$')
PRIVATE_FIELDS = ('python_executable', 'cpu_runtime', 'model_dir', 'model_manifest', 'reference_audio', 'reference_manifest')


class NarratorError(AppError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _error(code, message):
    raise NarratorError(code, message)


def validate_request(data):
    if not isinstance(data, dict) or set(data) != {'profile_id', 'blocks'} or data.get('profile_id') != PROFILE_ID:
        _error('invalid_request', 'El pedido de locución debe indicar el perfil autorizado y sus bloques de texto.')
    if not isinstance(data['blocks'], list) or not 1 <= len(data['blocks']) <= 300:
        _error('invalid_request', 'El pedido de locución necesita bloques de texto válidos.')
    blocks, identifiers, words, characters = [], set(), 0, 0
    for block in data['blocks']:
        if not isinstance(block, dict) or set(block) != {'id', 'text'}:
            _error('invalid_request', 'Cada bloque admite solamente id y text.')
        ident, text = block['id'], block['text']
        if not isinstance(ident, str) or not SAFE_ID.fullmatch(ident) or ident in identifiers:
            _error('invalid_request', 'Los identificadores de bloques deben ser únicos y seguros.')
        if not isinstance(text, str) or any(ord(c) < 32 and c not in '\t\r\n' for c in text):
            _error('invalid_request', 'El texto de locución contiene un formato inválido.')
        text = ' '.join(text.split())
        count = len(text.split())
        if not text or count > 45:
            _error('invalid_request', 'Cada bloque de locución debe contener entre 1 y 45 palabras.')
        identifiers.add(ident)
        words += count
        characters += len(text)
        blocks.append({'id': ident, 'text': text})
    if words > 300 or characters > 6000:
        _error('invalid_request', 'La locución admite hasta 300 palabras y 6000 caracteres en total.')
    return {'profile_id': PROFILE_ID, 'blocks': blocks}


def request_digest(request):
    return _digest(validate_request(request))


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def _read(path, limit=100000):
    try:
        path = Path(path)
        if not path.is_file() or path.stat().st_size > limit:
            raise ValueError()
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (OSError, ValueError, UnicodeError):
        _error('narrator_unavailable', 'Falta un registro local válido para la locución.')


def _safe(base, relative):
    base = Path(base).resolve()
    if not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative or relative.startswith('/') or '..' in Path(relative).parts:
        _error('invalid_request', 'Ruta de locución inválida.')
    path = base / relative
    if not path.resolve().is_relative_to(base):
        _error('invalid_request', 'La ruta de locución sale del espacio autorizado.')
    for part in (path, *path.parents):
        if part == base.parent:
            break
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            _error('invalid_request', 'No se admiten enlaces en los archivos de locución.')
    return path


def _workspace(root, workspace):
    root = Path(root).resolve()
    value = Path(workspace).absolute()
    if not value.is_relative_to(root) or not value.is_dir():
        _error('invalid_request', 'El espacio de locución debe existir dentro del proyecto.')
    relative = value.relative_to(root)
    if not relative.parts or relative.parts[0] not in ('runtime', 'entregas') or len(relative.parts) < 2:
        _error('invalid_request', 'La locución requiere una carpeta privada de producción.')
    return _safe(root, relative.as_posix())


def _preflight(root):
    root = Path(root).resolve()
    profile = _read(_safe(root, 'config/narrator-profile.json'))
    config = _read(_safe(root, 'runtime/narrator.private.json'))
    if profile.get('profile_id') != PROFILE_ID or config.get('profile_id') != PROFILE_ID or config.get('enabled') is not True or config.get('schema_version') != 1:
        _error('narrator_unavailable', 'La voz de locutor no está habilitada con el perfil autorizado.')
    paths = {}
    for field in PRIVATE_FIELDS:
        candidate = config.get(field)
        if not isinstance(candidate, str) or not Path(candidate).is_absolute():
            _error('narrator_unavailable', 'La configuración de locución necesita rutas administrativas absolutas.')
        path = Path(candidate).resolve()
        if not (path.is_dir() if field == 'model_dir' else path.is_file()):
            _error('narrator_unavailable', 'Falta un componente local de la voz de locutor.')
        paths[field] = path
    sources = []
    for field in ('cpu_runtime', 'model_manifest', 'reference_manifest', 'reference_audio'):
        sha = file_digest(paths[field])
        expected = profile['reference_sha256' if field == 'reference_audio' else field + '_sha256']
        if sha != expected:
            _error('narrator_unavailable', 'Cambió una fuente fijada del perfil de locución.')
        sources.append({'kind': field, 'name': paths[field].name, 'sha256': sha, 'bytes': paths[field].stat().st_size})
    reference = _read(paths['reference_manifest'])
    if reference.get('sha256') != profile['reference_sha256'] or reference.get('text') != profile['reference_text'] or reference.get('source_sha256') != profile['reference_source_sha256']:
        _error('narrator_unavailable', 'La procedencia de la referencia no corresponde a la voz autorizada.')
    source = Path(reference.get('source', ''))
    if not source.is_absolute() or not source.is_file() or file_digest(source) != profile['reference_source_sha256']:
        _error('narrator_unavailable', 'No se pudo verificar el origen de la referencia de locución.')
    sources.append({'kind': 'reference_origin', 'name': source.name, 'sha256': profile['reference_source_sha256'], 'bytes': source.stat().st_size})
    model = _read(paths['model_manifest'])
    if model.get('model') != profile['model'] or model.get('revision') != profile['model_revision'] or not model.get('files'):
        _error('narrator_unavailable', 'El modelo local no corresponde a la versión fijada.')
    for entry in model['files']:
        path = _safe(paths['model_dir'], entry.get('rfilename'))
        if not path.is_file() or path.stat().st_size != entry.get('size'):
            _error('narrator_unavailable', 'El modelo local está incompleto; no se descarga automáticamente.')
        sha = file_digest(path)
        expected = entry.get('lfs', {}).get('sha256')
        if expected and sha != expected:
            _error('narrator_unavailable', 'La huella de un archivo del modelo local no coincide.')
        sources.append({'kind': 'model', 'name': entry['rfilename'], 'sha256': sha, 'bytes': path.stat().st_size})
    contract = {'profile_id': PROFILE_ID, 'profile_sha256': _digest(profile), 'model': profile['model'],
                'model_revision': profile['model_revision'], 'reference_sha256': profile['reference_sha256'],
                'settings': profile['settings'], 'decoder_state': profile['decoder_state'],
                'cpu_threads': 2, 'sample_rate': 24000, 'block_gap_seconds': profile['block_gap_seconds'],
                'source_files': sources}
    return paths, profile, contract


def preflight(root):
    """Read-only verification; does not import the runtime or load any model."""
    _, _, contract = _preflight(root)
    return {'available': True, **contract}


@contextlib.contextmanager
def _lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as stream:
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            _error('narrator_busy', 'La voz de locutor ya está generando otro pedido.')
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == 'nt':
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def inspect_wav(path):
    """Verify the entire FLOAT/PCM WAV without requiring the model's Python environment."""
    try:
        with Path(path).open('rb') as stream:
            header = stream.read(12)
            if len(header) != 12 or header[:4] != b'RIFF' or header[8:] != b'WAVE' or struct.unpack('<I', header[4:8])[0] + 8 != Path(path).stat().st_size:
                raise ValueError()
            fmt, data = None, None
            while chunk := stream.read(8):
                if len(chunk) != 8:
                    raise ValueError()
                tag, length = struct.unpack('<4sI', chunk)
                if length > 200_000_000:
                    raise ValueError()
                value = stream.read(length)
                if len(value) != length:
                    raise ValueError()
                if tag == b'fmt ':
                    fmt = struct.unpack('<HHIIHH', value[:16])
                elif tag == b'data':
                    if data is not None:
                        raise ValueError()
                    data = value
                if length % 2:
                    stream.read(1)
            if not fmt or data is None:
                raise ValueError()
            kind, channels, rate, byte_rate, alignment, bits = fmt
            if channels != 1 or rate != 24000 or (kind, bits) not in ((3, 32), (1, 16)) or alignment != bits // 8 or byte_rate != rate * alignment or len(data) % alignment:
                raise ValueError()
            values = array.array('f' if kind == 3 else 'h')
            values.frombytes(data)
            if sys.byteorder != 'little':
                values.byteswap()
            scale = 1 if kind == 3 else 32768
            peak = max((abs(value / scale) for value in values), default=0)
            if len(values) < 2400 or not all(math.isfinite(value) for value in values) or peak < .00001:
                raise ValueError()
            return {'sample_rate': rate, 'channels': channels, 'frames': len(values),
                    'duration_seconds': len(values) / rate, 'peak': peak, 'sha256': file_digest(path)}
    except (OSError, ValueError, struct.error, OverflowError):
        _error('output_invalid', 'La locución generada está vacía, truncada o no es un WAV limpio válido.')


def _child_environment():
    keys = ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'COMSPEC', 'PATHEXT', 'PROCESSOR_ARCHITECTURE')
    env = {key: os.environ[key] for key in keys if key in os.environ}
    env.update(PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
               HF_DATASETS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1', DO_NOT_TRACK='1',
               CUDA_VISIBLE_DEVICES='', GGML_VK_VISIBLE_DEVICES='none')
    for key in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS'):
        env[key] = '2'
    return env


def _run_child(root, attempt, paths, should_stop):
    command = [str(paths['python_executable']), '-I', '-B', str(Path(__file__).resolve()), '_child',
               '--root', str(root), '--attempt', attempt.name]
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    with (attempt / 'generation.log').open('w', encoding='utf-8') as log:
        process = subprocess.Popen(command, cwd=attempt, env=_child_environment(), stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, creationflags=flags)
        started = time.monotonic()
        try:
            while process.poll() is None:
                if should_stop():
                    _error('generation_cancelled', 'La generación de locución fue detenida; no se reintentará automáticamente.')
                if time.monotonic() - started > TIMEOUT_SECONDS:
                    _error('generation_failed', 'La locución superó el tiempo de ejecución; necesita revisión técnica.')
                time.sleep(.2)
            if process.returncode:
                _error('generation_failed', 'La locución local no pudo completarse. El registro técnico permanece privado.')
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


def _verify_generated(attempt, request, contract):
    generated = _read(attempt / 'generated.json')
    if generated.get('status') != 'complete' or generated.get('request_sha256') != request_digest(request) or generated.get('contract_sha256') != _digest(contract):
        _error('output_invalid', 'La locución no corresponde al pedido y al perfil verificados.')
    rows = generated.get('blocks', [])
    if not isinstance(rows, list) or len(rows) != len(request['blocks']):
        _error('output_invalid', 'La locución no contiene todos los bloques solicitados.')
    cursor, records = 0, []
    gap = round(contract['block_gap_seconds'] * 24000)
    for index, (row, block) in enumerate(zip(rows, request['blocks'])):
        if row.get('id') != block['id'] or row.get('text') != block['text'] or not isinstance(row.get('code_count'), int) or not 0 < row['code_count'] < contract['settings']['max_steps']:
            _error('output_invalid', 'Un bloque de locución está incompleto o alcanzó el límite de generación.')
        audio = inspect_wav(_safe(attempt, f'blocks/{block["id"]}.wav'))
        if row.get('audio_sha256') != audio['sha256'] or row.get('frames') != audio['frames']:
            _error('output_invalid', 'Cambió un bloque de locución antes de terminar su revisión.')
        records.append({**block, 'start_seconds': cursor / 24000, 'end_seconds': (cursor + audio['frames']) / 24000,
                        'duration_seconds': audio['duration_seconds'], 'frames': audio['frames'], 'audio_sha256': audio['sha256'],
                        'code_count': row['code_count'], 'generation_seconds': row.get('generation_seconds')})
        cursor += audio['frames'] + (gap if index < len(rows) - 1 else 0)
    audio = inspect_wav(attempt / 'narrator.wav')
    if audio['frames'] != cursor or generated.get('audio_sha256') != audio['sha256']:
        _error('output_invalid', 'La locución final no conserva la duración y la huella de sus bloques.')
    return audio, records


def _result(audio, manifest, reused):
    return {'audio_path': 'material/narrator.wav', 'manifest_path': 'material/narrator.json',
            'profile_id': PROFILE_ID, 'request_sha256': manifest['request_sha256'],
            'audio_sha256': audio['sha256'], 'manifest_sha256': _digest_file_manifest(manifest), 'reused': reused}


def _digest_file_manifest(manifest):
    return hashlib.sha256((json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8')).hexdigest()


def generate_narration(root, workspace, should_stop=None):
    """Generate once, or reuse only an exact, complete, independently verified prior result."""
    root = Path(root).resolve()
    workspace = _workspace(root, workspace)
    should_stop = should_stop or (lambda: False)
    request_path = _safe(workspace, 'output/narration-request.json')
    try:
        request = validate_request(_read(request_path, limit=64000))
    except NarratorError as error:
        raise NarratorError('invalid_request', str(error)) from None
    requested_sha = request_digest(request)
    key = hashlib.sha256(workspace.relative_to(root).as_posix().encode()).hexdigest()
    attempt = _safe(root, 'runtime/narrator-attempts/' + key)
    audio_path, manifest_path = (_safe(workspace, 'material/' + name) for name in ('narrator.wav', 'narrator.json'))
    with _lock(_safe(root, 'runtime/locks/narrator.lock')):
        paths, profile, contract = _preflight(root)
        if any(path.is_relative_to(workspace) for path in paths.values()):
            _error('narrator_unavailable', 'Los componentes de voz deben provenir de la configuración administrativa, fuera del pedido.')
        if attempt.exists():
            receipt = _read(attempt / 'receipt.json')
            if receipt.get('status') != 'complete' or receipt.get('request_sha256') != requested_sha or receipt.get('contract_sha256') != _digest(contract):
                _error('generation_uncertain', 'Existe una locución previa distinta o incompleta. Se conserva y no se reintenta automáticamente.')
            manifest = _read(manifest_path)
            audio = inspect_wav(audio_path)
            if manifest.get('status') != 'complete' or manifest.get('request_sha256') != requested_sha or manifest.get('audio_sha256') != audio['sha256'] or manifest.get('profile_id') != PROFILE_ID or receipt.get('manifest_sha256') != file_digest(manifest_path) or receipt.get('audio_sha256') != audio['sha256']:
                _error('output_invalid', 'La locución existente cambió y no puede reutilizarse.')
            result = _result(audio, manifest, True)
            result['manifest_sha256'] = file_digest(manifest_path)
            return result
        if audio_path.exists() or manifest_path.exists() or _safe(workspace, 'material/narrator.partial.wav').exists():
            _error('generation_uncertain', 'Hay archivos de locución sin un recibo completo; no se sobrescriben.')
        if should_stop():
            _error('generation_cancelled', 'La generación de locución fue detenida antes de comenzar.')
        attempt.mkdir(parents=True)
        receipt = {'status': 'pending', 'request_sha256': requested_sha, 'contract_sha256': _digest(contract), 'created_at': now()}
        write_json(attempt / 'request.json', request)
        write_json(attempt / 'contract.json', contract)
        write_json(attempt / 'receipt.json', receipt)
        try:
            _run_child(root, attempt, paths, should_stop)
            if request_digest(validate_request(_read(request_path, limit=64000))) != requested_sha:
                _error('output_invalid', 'El guion de locución cambió durante la generación.')
            audio, blocks = _verify_generated(attempt, request, contract)
            manifest = {'schema_version': 1, 'status': 'complete', 'profile_id': PROFILE_ID,
                        'request_sha256': requested_sha, 'audio_sha256': audio['sha256'],
                        'audio_path': 'material/narrator.wav', **{k: audio[k] for k in ('duration_seconds', 'sample_rate', 'channels', 'frames', 'peak')},
                        'blocks': blocks, 'model': contract['model'], 'model_revision': contract['model_revision'],
                        'reference_sha256': contract['reference_sha256'], 'settings': contract['settings'],
                        'source_files': contract['source_files'], 'profile_sha256': contract['profile_sha256'],
                        'cpu_threads': 2, 'gpu': False, 'decoder_state': profile['decoder_state'],
                        'new_tts_generation': True, 'reused_prior_narration_pcm': False,
                        'music_added': False, 'speed_changed': False, 'block_gap_seconds': profile['block_gap_seconds'],
                        'review': {'asr': 'pending', 'listening': 'pending', 'voice_identity_guaranteed': False},
                        'generated_at': now()}
            receipt.update(status='committing', audio_sha256=audio['sha256'])
            write_json(attempt / 'receipt.json', receipt)
            audio_path.parent.mkdir(parents=True, exist_ok=True)
            partial = _safe(workspace, 'material/narrator.partial.wav')
            with (attempt / 'narrator.wav').open('rb') as src, partial.open('xb') as dst:
                shutil.copyfileobj(src, dst)
                dst.flush()
                os.fsync(dst.fileno())
            if inspect_wav(partial)['sha256'] != audio['sha256']:
                _error('output_invalid', 'La copia de la locución no quedó íntegra.')
            _safe(workspace, 'material/narrator.wav')
            if audio_path.exists() or manifest_path.exists():
                _error('generation_uncertain', 'Aparecieron archivos de locución durante la generación; no se sobrescriben.')
            partial.rename(audio_path)
            write_json(manifest_path, manifest)
            receipt.update(status='complete', manifest_sha256=file_digest(manifest_path), finished_at=now())
            write_json(attempt / 'receipt.json', receipt)
            result = _result(audio, manifest, False)
            result['manifest_sha256'] = receipt['manifest_sha256']
            return result
        except BaseException as error:
            receipt.update(status='uncertain', error_code=getattr(error, 'code', 'generation_failed'), finished_at=now())
            write_json(attempt / 'receipt.json', receipt)
            if isinstance(error, NarratorError):
                raise
            raise NarratorError('generation_failed', 'La locución no pudo completarse. Se conservó el intento para revisión técnica.') from None


def _offline_guard(event, args):
    if event.startswith('socket.') and event in ('socket.connect', 'socket.connect_ex', 'socket.getaddrinfo', 'socket.bind'):
        _error('generation_failed', 'La voz local no permite conexiones de red.')


def _generate_child(root, attempt_id):
    if not re.fullmatch(r'[a-f0-9]{64}', attempt_id):
        _error('invalid_request', 'Identificador de intento inválido.')
    root = Path(root).resolve()
    attempt = _safe(root, 'runtime/narrator-attempts/' + attempt_id)
    request = validate_request(_read(attempt / 'request.json', 64000))
    expected = _read(attempt / 'contract.json')
    paths, profile, contract = _preflight(root)
    receipt = _read(attempt / 'receipt.json')
    if expected != contract or receipt.get('status') != 'pending' or receipt.get('request_sha256') != request_digest(request):
        _error('generation_uncertain', 'El intento de locución no corresponde al contrato fijado.')
    if (paths['cpu_runtime'].parent / 'generation.lock').exists():
        _error('narrator_busy', 'El runtime original de locución está ocupado.')
    sys.dont_write_bytecode = True
    sys.addaudithook(_offline_guard)
    # The original package only creates its file logger when it has no handlers.
    logger = logging.getLogger('qwen3_tts_gguf')
    logger.addHandler(logging.StreamHandler(sys.stdout))
    spec = importlib.util.spec_from_file_location('narrator_cpu_runtime', paths['cpu_runtime'])
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    import numpy as np
    import soundfile as sf
    engine = None
    blocks, chunks = [], []
    try:
        engine = runtime.TTSEngine(model_dir=str(paths['model_dir']), onnx_provider='CPU', llm_use_gpu=False,
                                   subprocess_decoder=False, chunk_size=12)
        stream = engine.create_stream(n_ctx=1024)
        if not stream.set_voice(str(paths['reference_audio']), profile['reference_text']):
            _error('generation_failed', 'No se pudo preparar la voz de locutor autorizada.')
        config = runtime.TTSConfig(**profile['settings'])
        (attempt / 'blocks').mkdir()
        for index, block in enumerate(request['blocks']):
            stream.voice.final_state = None
            started = time.monotonic()
            result = stream.clone(block['text'], language='spanish', zero_shot=False, config=config)
            if result is None or result.audio is None or not len(result.audio) or result.codes is None or not 0 < len(result.codes) < config.max_steps:
                _error('output_invalid', 'Un bloque de locución quedó vacío o alcanzó el límite de generación.')
            samples = np.asarray(result.audio, dtype=np.float32)
            if samples.ndim != 1 or not np.isfinite(samples).all():
                _error('output_invalid', 'La locución generó muestras inválidas.')
            part = _safe(attempt, f'blocks/{block["id"]}.partial.wav')
            dest = _safe(attempt, f'blocks/{block["id"]}.wav')
            sf.write(str(part), samples, 24000, subtype='FLOAT')
            audio = inspect_wav(part)
            part.rename(dest)
            blocks.append({**block, 'code_count': len(result.codes), 'frames': audio['frames'],
                           'audio_sha256': audio['sha256'], 'generation_seconds': round(time.monotonic() - started, 3)})
            chunks.append(samples)
            if index < len(request['blocks']) - 1:
                chunks.append(np.zeros(round(profile['block_gap_seconds'] * 24000), dtype=np.float32))
        final = np.concatenate(chunks)
        sf.write(str(attempt / 'narrator.partial.wav'), final, 24000, subtype='FLOAT')
        audio = inspect_wav(attempt / 'narrator.partial.wav')
        (attempt / 'narrator.partial.wav').rename(attempt / 'narrator.wav')
        write_json(attempt / 'generated.json', {'status': 'complete', 'request_sha256': request_digest(request),
                    'contract_sha256': _digest(contract), 'audio_sha256': audio['sha256'], 'blocks': blocks})
    finally:
        if engine is not None:
            engine.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('preflight', 'generate', '_child'))
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--workspace', type=Path)
    parser.add_argument('--attempt')
    args = parser.parse_args()
    try:
        if args.command == '_child':
            _generate_child(args.root, args.attempt or '')
            return 0
        if args.command == 'preflight':
            data = preflight(args.root)
            result = {key: data[key] for key in ('available', 'profile_id', 'model', 'model_revision', 'reference_sha256', 'cpu_threads')}
            result['source_files_verified'] = len(data['source_files'])
        else:
            if args.workspace is None:
                _error('invalid_request', 'Indicá el espacio privado de producción.')
            result = generate_narration(args.root, args.workspace)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (NarratorError, OSError, ValueError) as error:
        print(json.dumps({'error': getattr(error, 'code', 'narrator_unavailable'),
                          'message': str(error) if isinstance(error, NarratorError) else 'No se pudo preparar la locución local.'}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
