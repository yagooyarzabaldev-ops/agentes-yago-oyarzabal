"""Sites intake bridge. Delivers only after exact-file checks; never publishes to social networks."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .config import AppError, Config
from .store import Store, file_digest, write_json
from .portal_references import collect as collect_references
from .production_request import collect_music
from .delivery_review import stream_timing


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise AppError('El portal redirigió la conexión. Verificá su URL; no se envió la credencial al destino.')


def validate_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', value):
        raise AppError('Identificador del portal inválido.')
    return value


class Portal:
    def __init__(self, config_path=None, root=None):
        self.config = Config(root=root)
        path = Path(config_path) if config_path else self.config.runtime / 'portal.private.json'
        try:
            value = json.loads(path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            raise AppError('Falta la conexión privada del portal en runtime/portal.private.json.') from None
        self.url = value.get('base_url', '').rstrip('/')
        parsed = urllib.parse.urlsplit(self.url)
        if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment:
            raise AppError('La conexión debe usar un origen HTTPS sin credenciales ni rutas.')
        self.token = value.get('token', '')
        if not isinstance(self.token, str) or len(self.token) < 32:
            raise AppError('Falta la credencial de servicio del portal.')
        self.opener = urllib.request.build_opener(NoRedirect())
        self.root = self.config.runtime / 'portal'

    def request(self, path, data=None, method=None, raw=None):
        if not path.startswith('/') or '..' in path or '\\' in path or '://' in path:
            raise AppError('Ruta de portal inválida.')
        payload = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json',
                   'User-Agent': 'InfiniteProcess-Portal/1.0'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        elif raw is not None:
            headers['Content-Type'] = 'application/octet-stream'
        request = urllib.request.Request(self.url + '/api' + path, data=payload, headers=headers, method=method)
        try:
            return self.opener.open(request, timeout=90)
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read(10000)).get('error', 'Operación rechazada.')
            except (ValueError, AttributeError):
                message = 'Operación rechazada por el portal.'
            raise AppError(f'Portal HTTP {exc.code}: {message}') from None
        except urllib.error.URLError:
            raise AppError('No se pudo conectar al portal. No se reintenta una escritura incierta.') from None

    def call(self, path, data=None, method=None):
        with self.request(path, data, method) as response:
            return json.load(response)

    def get(self, job_id):
        return self.call('/jobs/' + validate_id(job_id))

    def list(self):
        return self.call('/jobs?scope=all')['jobs']

    def download(self, asset, directory):
        asset_id = validate_id(asset['id'])
        # Remote filenames are display data, never paths.
        suffix = Path(asset['name'].replace('\\', '/')).suffix.lower()
        if not re.fullmatch(r'\.[a-z0-9]{1,8}', suffix):
            suffix = '.bin'
        target = directory / (asset_id + suffix)
        manifest = target.with_suffix(target.suffix + '.json')
        if target.is_file() and manifest.is_file():
            prior = json.loads(manifest.read_text(encoding='utf-8'))
            if prior.get('etag') == asset.get('etag') and prior.get('sha256') == file_digest(target):
                return str(target)
        temporary = target.with_suffix(target.suffix + '.part')
        digest = hashlib.sha256()
        total = 0
        try:
            with self.request('/files/' + asset_id) as response, temporary.open('wb') as output:
                while block := response.read(1024 * 1024):
                    total += len(block)
                    if total > asset['size']:
                        raise AppError('La descarga supera el tamaño registrado.')
                    digest.update(block)
                    output.write(block)
            if total != asset['size']:
                raise AppError('La descarga quedó incompleta.')
            temporary.replace(target)
            write_json(manifest, dict(asset, sha256=digest.hexdigest(), local_path=str(target)))
            return str(target)
        finally:
            temporary.unlink(missing_ok=True)

    def pull(self, job_id):
        detail = self.get(job_id)
        job = detail['job']
        if job['state'] == 'draft':
            raise AppError('El cliente todavía no envió este borrador.')
        directory = self.root / validate_id(job_id)
        material = directory / 'material'
        material.mkdir(parents=True, exist_ok=True)
        store = Store(self.config.runtime)
        refs = '\n'.join(f"- {r['url']} — {r.get('note', '')}" for r in job['references'])
        idea = f"{job['title']}\n\n{job['brief']}\n\nReferencias visuales:\n{refs}"
        local = store.create(idea, source=f"portal:{self.url}:{job_id}", video_format='editorial')
        if not job.get('local_job'):
            detail = self.call(f'/jobs/{job_id}/link-local', {'revision': job['revision'], 'localJob': local['id']})
            job = detail['job']
        elif job['local_job'] != local['id']:
            raise AppError('El vínculo local no coincide; revisá la conexión antes de continuar.')
        paths = [self.download(asset, material) for asset in detail['files'] if asset['kind'] == 'source' and asset['state'] == 'ready']
        # Keep website approvals separate from the CLI plan's approval schema.
        # Never synthesize a CLI approval or treat a planning result as a rendered reel.
        reference_images, reference_notes = collect_references(job['references'], directory / 'references')
        music = collect_music(job, detail['files'], paths, directory / 'music')
        snapshot = dict(detail, local_job_id=local['id'], local_files=paths, local_reference_images=reference_images,
                        reference_notes=reference_notes, selected_music=music, portal_url=self.url)
        write_json(directory / 'pedido.json', snapshot)
        write_json(directory / f"pedido-r{job['revision']}.json", snapshot)
        if job.get('script'):
            (directory / f"guion-v{job['script_revision']}.txt").write_text(job['script'] + '\n', encoding='utf-8')
        local['portal'] = {'id': job_id, 'url': self.url, 'snapshot': str(directory / 'pedido.json'), 'state': job['state'], 'script_revision': job['script_revision'], 'approved_script_revision': job['approved_script_revision']}
        store.save(local)
        return {'id': job_id, 'local_job': local['id'], 'state': job['state'], 'snapshot': str(directory / 'pedido.json'), 'files': len(paths)}

    def script(self, job_id, path):
        job = self.get(job_id)['job']
        text = Path(path).read_text(encoding='utf-8-sig').strip()
        # A retry retains its script but claim moves it back to producing. In that
        # state the same text still needs the server transition before reel upload.
        approved = (job.get('script_revision', 0) > 0
                    and job.get('approved_script_revision') == job.get('script_revision'))
        compatible = job.get('state') in ('script_approved', 'reel_review', 'reel_changes', 'delivered')
        if job['script'] == text and approved and compatible:
            return {'id': job_id, 'state': job['state'], 'script_revision': job['script_revision'], 'unchanged': True}
        result = self.call(f'/jobs/{validate_id(job_id)}/script', {'revision': job['revision'], 'script': text})
        return {k: result['job'][k] for k in ('id', 'state', 'script_revision')}

    def thumbnail(self, job_id, path, script_version, expected_sha):
        path = Path(path)
        if not path.is_file() or path.suffix.lower() not in ('.png', '.jpg', '.jpeg') or not 0 < path.stat().st_size <= 10 * 1024 * 1024:
            raise AppError('Falta una portada válida de hasta 10 MB para este reel.')
        if file_digest(path) != expected_sha:
            raise AppError('La portada cambió después de su revisión visual.')
        directory = self.root / validate_id(job_id)
        directory.mkdir(parents=True, exist_ok=True)
        receipt_path = directory / f'thumbnail-{expected_sha}-v{script_version}.json'
        if receipt_path.is_file():
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            asset_id = receipt.get('asset_id')
            if not asset_id:
                raise AppError('La creación anterior de la portada quedó incierta. No se repitió.')
            ready = any(item['id'] == asset_id and item['state'] == 'ready' for item in self.get(job_id)['files'])
            if not ready:
                raise AppError('La carga anterior de la portada está pendiente o es incierta. No se repitió.')
        else:
            write_json(receipt_path, {'sha256': expected_sha, 'state': 'create_pending', 'script_revision': script_version})
            target = self.call(f'/jobs/{job_id}/files', {'kind': 'thumbnail', 'name': path.name,
                                                       'size': path.stat().st_size, 'scriptRevision': script_version})
            asset_id = target['id']
            write_json(receipt_path, {'asset_id': asset_id, 'sha256': expected_sha, 'state': 'uploading'})
            with path.open('rb') as stream:
                part = 0
                while block := stream.read(target['chunkSize']):
                    part += 1
                    with self.request(f'/files/{asset_id}/parts/{part}', method='PUT', raw=block) as response:
                        json.load(response)
            self.call(f'/files/{asset_id}/complete', {})
        remote_hash = hashlib.sha256()
        with self.request('/files/' + asset_id) as response:
            while block := response.read(1024 * 1024):
                remote_hash.update(block)
        if remote_hash.hexdigest() != expected_sha or file_digest(path) != expected_sha:
            raise AppError('La portada cargada no coincide con la imagen revisada.')
        write_json(receipt_path, {'asset_id': asset_id, 'sha256': expected_sha, 'state': 'verified'})
        return asset_id

    def continue_review(self, job_id, run_id, script_path, video_sha, review_sha, superseded_preview_sha=None):
        """Resume delivery of an already reviewed export, never generation."""
        job_id, run_id = validate_id(job_id), validate_id(run_id)
        if not all(isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) for value in (video_sha, review_sha)):
            raise AppError('Faltan las huellas del export y su revisión completa.')
        script = Path(script_path).read_text(encoding='utf-8-sig').strip()
        if not 20 <= len(script) <= 40000:
            raise AppError('El guion revisado está vacío o excede el límite del portal.')
        receipt_path = self.root / job_id / f'continue-review-{run_id}.json'
        identity = {'job_id': job_id, 'run_id': run_id, 'video_sha256': video_sha,
                    'review_sha256': review_sha, 'script_sha256': hashlib.sha256(script.encode()).hexdigest()}
        if superseded_preview_sha is not None:
            if not isinstance(superseded_preview_sha, str) or not re.fullmatch(r'[a-f0-9]{64}', superseded_preview_sha):
                raise AppError('Falta la huella del borrador que corrige la revisión editorial.')
            identity['superseded_preview_sha256'] = superseded_preview_sha
        previous = json.loads(receipt_path.read_text(encoding='utf-8')) if receipt_path.is_file() else None
        if previous and any(previous.get(key) != value for key, value in identity.items()):
            raise AppError('La continuación anterior pertenece a otro paquete. No se repitió.')
        current = self.get(job_id)['job']

        def confirmed(job):
            completion = job.get('review_completion') or {}
            return (job.get('id') == job_id and job.get('run_id') == run_id
                    and job.get('state') in ('script_approved', 'delivered')
                    and completion.get('runId') == run_id and completion.get('videoSha256') == video_sha
                    and completion.get('reviewSha256') == review_sha
                    and completion.get('supersededPreviewSha256') == superseded_preview_sha
                    and completion.get('scriptRevision') == job.get('script_revision')
                    and job.get('approved_script_revision') == job.get('script_revision')
                    and job.get('script') == script)

        if confirmed(current):
            write_json(receipt_path, dict(identity, state='continued', script_revision=current['script_revision']))
            return current
        if previous:
            raise AppError('La continuación de revisión está pendiente o incierta. No se repitió la escritura.')
        self.pending_preview_job(current, job_id, run_id)
        marker = dict(identity, state='continue_pending', revision=current['revision'],
                      previous_script_revision=current['script_revision'])
        write_json(receipt_path, marker)
        try:
            payload = {
                'revision': current['revision'], 'runId': run_id, 'scriptRevision': current['script_revision'],
                'script': script, 'videoSha256': video_sha, 'reviewSha256': review_sha}
            if superseded_preview_sha is not None:
                payload['supersededPreviewSha256'] = superseded_preview_sha
            result = self.call(f'/jobs/{job_id}/continue-review', payload)['job']
        except Exception:
            result = self.get(job_id)['job']
        if not confirmed(result):
            raise AppError('No se confirmó la continuación del paquete revisado. No se repitió la escritura.')
        write_json(receipt_path, dict(marker, state='continued', script_revision=result['script_revision']))
        return result

    @staticmethod
    def pending_preview_job(job, job_id, run_id, script_revision=None):
        if (job.get('id') != job_id or job.get('run_id') != run_id
                or job.get('state') != 'needs_attention' or job.get('review_pending') is not True
                or (script_revision is not None and job.get('script_revision') != script_revision)):
            raise AppError('El borrador requiere el mismo pedido y ejecución detenidos por revisión pendiente.')
        return job

    def preview(self, job_id, path, run_id):
        """Attach private, technically readable bytes without changing the delivery gate."""
        job_id, run_id = validate_id(job_id), validate_id(run_id)
        with Store(self.config.runtime).lock(job_id):
            return self._preview(job_id, Path(path).resolve(), run_id)

    def _preview(self, job_id, path, run_id):
        detail = self.get(job_id)
        job = self.pending_preview_job(detail['job'], job_id, run_id)
        script_revision = job['script_revision']
        if path.suffix.lower() != '.mp4' or not path.is_file():
            raise AppError('Se requiere un archivo MP4 existente para la vista previa.')
        size = path.stat().st_size
        if not 0 < size <= 750 * 1024 * 1024:
            raise AppError('El borrador debe tener contenido y no superar 750 MB.')
        sha = file_digest(path)
        probe = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)],
                               capture_output=True, text=True, timeout=60)
        if probe.returncode:
            raise AppError('FFprobe no pudo leer el borrador.')
        metadata = json.loads(probe.stdout)
        duration = float(metadata.get('format', {}).get('duration', 0))
        if (not math.isfinite(duration) or duration <= 0
                or not any(stream.get('codec_type') == 'video' for stream in metadata.get('streams', []))):
            raise AppError('El borrador no contiene un video reproducible.')
        decode = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(path),
                                 '-map', '0:v', '-map', '0:a?', '-f', 'null', '-'], capture_output=True, timeout=600)
        if decode.returncode:
            raise AppError('El borrador tiene errores de decodificación. No se cargó.')
        if file_digest(path) != sha or path.stat().st_size != size:
            raise AppError('El borrador cambió durante la comprobación técnica.')

        # One receipt per run prevents a different hash from silently starting another upload.
        receipt_path = self.root / job_id / f'preview-{run_id}.json'
        identity = {'job_id': job_id, 'run_id': run_id, 'script_revision': script_revision,
                    'name': f'borrador-{run_id}.mp4', 'size': size, 'sha256': sha}
        existed = receipt_path.is_file()
        if existed:
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            if any(receipt.get(key) != value for key, value in identity.items()):
                raise AppError('El recibo de borrador corresponde a otro archivo o revisión. No se repitió la carga.')
        else:
            receipt = dict(identity, file=str(path), state='create_pending', technical_decode=True,
                           perceptual_review='pending')
            write_json(receipt_path, receipt)

        # Refresh after the local decode. A lost create response is reconciled by the
        # deterministic run-specific name, never by creating a second multipart upload.
        detail = self.get(job_id)
        self.pending_preview_job(detail['job'], job_id, run_id, script_revision)
        matches = [asset for asset in detail.get('files', [])
                   if asset.get('kind') == 'preview' and asset.get('name') == identity['name']
                   and asset.get('state') != 'aborted']
        if len(matches) > 1:
            raise AppError('Hay más de una carga de borrador para esta ejecución. Se requiere reconciliación.')
        asset = matches[0] if matches else None
        if asset:
            if (asset.get('script_revision') != script_revision or asset.get('size') != size
                    or (receipt.get('asset_id') and receipt['asset_id'] != asset.get('id'))):
                raise AppError('La carga remota del borrador no coincide con su recibo.')
            receipt['asset_id'] = validate_id(asset['id'])
            write_json(receipt_path, receipt)
            if asset.get('state') != 'ready':
                raise AppError('La carga del borrador quedó pendiente o incierta. No se repitió el multipart.')
        elif existed:
            raise AppError('La carga anterior del borrador no pudo reconciliarse. No se repitió.')
        else:
            target = self.call(f'/jobs/{job_id}/files', {'kind': 'preview', 'name': identity['name'],
                               'size': size, 'scriptRevision': script_revision, 'runId': run_id})
            receipt.update(asset_id=validate_id(target['id']), state='uploading')
            write_json(receipt_path, receipt)
            chunk_size = target.get('chunkSize')
            if type(chunk_size) is not int or not 0 < chunk_size <= 16 * 1024 * 1024:
                raise AppError('El portal devolvió un tamaño de parte inválido. La carga quedó pendiente.')
            with path.open('rb') as stream:
                part = 0
                while block := stream.read(chunk_size):
                    part += 1
                    with self.request(f"/files/{receipt['asset_id']}/parts/{part}", method='PUT', raw=block) as response:
                        json.load(response)
            if file_digest(path) != sha:
                raise AppError('El borrador cambió durante la carga. No se completó el multipart.')
            completed = self.call(f"/files/{receipt['asset_id']}/complete", {})
            if completed.get('sha256') != sha:
                raise AppError('La huella informada al completar el borrador no coincide.')
            receipt['state'] = 'uploaded'
            write_json(receipt_path, receipt)

        asset_id = receipt['asset_id']
        remote_hash = hashlib.sha256()
        total = 0
        with self.request('/files/' + asset_id) as response:
            while block := response.read(1024 * 1024):
                total += len(block)
                if total > size:
                    raise AppError('La vista previa remota supera el tamaño del archivo comprobado.')
                remote_hash.update(block)
        if total != size or remote_hash.hexdigest() != sha or file_digest(path) != sha:
            raise AppError('Los bytes del borrador remoto no coinciden con el archivo local.')
        current = self.pending_preview_job(self.get(job_id)['job'], job_id, run_id, script_revision)

        def confirm(value, reconciled=False):
            self.pending_preview_job(value, job_id, run_id, script_revision)
            if value.get('preview_id') != asset_id or value.get('preview_sha256') != sha:
                raise AppError('El portal no confirmó esta vista previa. No se repitió la escritura.')
            receipt.update(state='staged', sha256_verified=True)
            write_json(receipt_path, receipt)
            return {'id': job_id, 'state': 'needs_attention', 'asset_id': asset_id, 'sha256': sha,
                    'review_pending': True, 'reconciled': reconciled}

        if current.get('preview_id') == asset_id and current.get('preview_sha256') == sha:
            return confirm(current, reconciled=True)
        if receipt.get('state') in ('stage_pending', 'staged'):
            raise AppError('La publicación privada del borrador quedó incierta. No se repitió.')
        receipt['state'] = 'stage_pending'
        write_json(receipt_path, receipt)
        try:
            result = self.call(f'/jobs/{job_id}/stage-preview', {'revision': current['revision'], 'runId': run_id,
                                                               'assetId': asset_id, 'sha256': sha})
            return confirm(result['job'])
        except Exception:
            # Read-only reconciliation also covers a lost successful response.
            return confirm(self.get(job_id)['job'], reconciled=True)

    def reel(self, job_id, path, script_version, verification=None):
        path = Path(path).resolve()
        job = self.get(job_id)['job']
        if job['approved_script_revision'] != script_version or job['script_revision'] != script_version:
            raise AppError('El MP4 debe corresponder a la versión de guion aprobada que indiques.')
        if path.suffix.lower() != '.mp4' or not path.is_file():
            raise AppError('Se requiere un archivo MP4 existente.')
        if path.stat().st_size > 750 * 1024 * 1024:
            raise AppError('El MP4 supera el límite de 750 MB.')
        # Manual CLI and worker share the same fail-closed delivery path.
        if verification is None:
            from .portal_worker import validate_output
            workspace = path.parent.parent
            if path != workspace / 'output/reel.mp4':
                raise AppError('La entrega necesita el paquete revisado en output/reel.mp4.')
            _, verification = validate_output(workspace)
        sha = file_digest(path)
        gate = verification.get('delivery_review', {})
        audio_review = verification.get('audio_review', {})
        if (verification.get('video_sha256') != sha or gate.get('gate_version') != 1
                or gate.get('passed') is not True or gate.get('video_sha256') != sha
                or gate.get('visual_review') != 'performed' or gate.get('listening_review') != 'performed'
                or gate.get('thumbnail_review') != 'performed'
                or audio_review.get('passed') is not True or audio_review.get('export_sha256') != sha):
            raise AppError('No hay una revisión completa de imagen y audio para este archivo exacto. La entrega sigue pendiente.')
        cover = path.parent / 'portada.png'
        if not cover.is_file() or not 0 < cover.stat().st_size <= 10 * 1024 * 1024 or file_digest(cover) != gate.get('thumbnail_sha256'):
            raise AppError('Falta la portada exacta que pasó la revisión visual. No se inició la carga del reel.')
        probe = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)], capture_output=True, text=True, timeout=60)
        if probe.returncode:
            raise AppError('FFprobe no pudo leer el MP4.')
        metadata = json.loads(probe.stdout)
        if not any(s['codec_type'] == 'video' for s in metadata['streams']) or float(metadata.get('format', {}).get('duration', 0)) <= 0:
            raise AppError('El archivo no contiene un video reproducible.')
        streams = []
        for stream in metadata['streams']:
            if stream.get('codec_type') not in ('video', 'audio'):
                continue
            start, seconds = stream_timing({**stream, 'start_time': stream.get('start_time', 0)}, stream['codec_type'])
            streams.append({**{key: stream[key] for key in ('codec_type', 'codec_name', 'width', 'height', 'avg_frame_rate') if key in stream},
                            'duration': seconds, 'start_time': start})
        decode = subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(path), '-f', 'null', '-'], capture_output=True, timeout=600)
        if decode.returncode:
            raise AppError('El MP4 tiene errores de decodificación. No se entrega.')
        if file_digest(path) != sha:
            raise AppError('El MP4 cambió después de su revisión.')
        directory = self.root / validate_id(job_id)
        directory.mkdir(parents=True, exist_ok=True)
        receipt_path = directory / f'upload-{sha}-v{script_version}.json'
        if receipt_path.is_file():
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            asset_id = receipt.get('asset_id')
            if not asset_id:
                raise AppError('La creación anterior del reel quedó incierta. No se repitió.')
            files = self.get(job_id)['files']
            asset = next((f for f in files if f['id'] == asset_id and f['state'] == 'ready'), None)
            if not asset:
                raise AppError('Existe una carga pendiente o incierta. Revisala en el portal antes de repetirla.')
        else:
            receipt = {'sha256': sha, 'script_revision': script_version, 'file': str(path), 'state': 'create_pending'}
            write_json(receipt_path, receipt)
            target = self.call(f'/jobs/{job_id}/files', {'kind': 'reel', 'name': path.name, 'size': path.stat().st_size, 'scriptRevision': script_version})
            asset_id = target['id']
            receipt = {'asset_id': asset_id, 'sha256': sha, 'script_revision': script_version, 'file': str(path), 'state': 'uploading'}
            write_json(receipt_path, receipt)
            with path.open('rb') as stream:
                part = 0
                while block := stream.read(target['chunkSize']):
                    part += 1
                    with self.request(f'/files/{asset_id}/parts/{part}', method='PUT', raw=block) as response:
                        json.load(response)
            self.call(f'/files/{asset_id}/complete', {})
            receipt['state'] = 'uploaded'
            write_json(receipt_path, receipt)
        # Verify the actual uploaded bytes before offering this exact file for approval.
        remote_hash = hashlib.sha256()
        with self.request('/files/' + asset_id) as response:
            while block := response.read(1024 * 1024):
                remote_hash.update(block)
        if remote_hash.hexdigest() != sha:
            raise AppError('La huella del MP4 remoto no coincide. No se envió a revisión.')
        if file_digest(path) != sha:
            raise AppError('El MP4 cambió durante la carga. No se habilitó la entrega.')
        current = self.get(job_id)['job']
        if current.get('reel_id') == asset_id and current['state'] == 'delivered':
            return {'id': job_id, 'state': current['state'], 'asset_id': asset_id, 'sha256': sha, 'unchanged': True}
        if receipt.get('state') == 'stage_pending':
            raise AppError('La entrega anterior quedó incierta. No se repitió su confirmación.')
        thumbnail_sha = gate.get('thumbnail_sha256')
        thumbnail_id = self.thumbnail(job_id, path.parent / 'portada.png', script_version, thumbnail_sha)
        current = self.get(job_id)['job']
        quality = {'technicalPass': True, 'assetId': asset_id, 'scriptRevision': script_version, 'sha256': sha,
                   'duration': float(metadata['format']['duration']), 'fullDecode': True,
                   'metadataPass': True, 'streams': streams,
                   'deliveryReview': gate, 'audioReview': audio_review,
                   'humanApprovalRequired': False}
        receipt['state'] = 'stage_pending'
        write_json(receipt_path, receipt)
        result = self.call(f'/jobs/{job_id}/stage-reel', {'revision': current['revision'], 'assetId': asset_id, 'quality': quality,
                                                       'thumbnailId': thumbnail_id, 'thumbnailSha256': thumbnail_sha})
        write_json(receipt_path, dict(receipt, state=result['job']['state'], sha256_verified=True))
        return {'id': job_id, 'state': result['job']['state'], 'asset_id': asset_id, 'sha256': sha}


def main():
    parser = argparse.ArgumentParser(description='Conexión supervisada con el portal de pedidos de reels')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('list')
    commands.add_parser('sync')
    for command in ('pull', 'show'):
        commands.add_parser(command).add_argument('job')
    script = commands.add_parser('script')
    script.add_argument('job')
    script.add_argument('path')
    reel = commands.add_parser('reel')
    reel.add_argument('job')
    reel.add_argument('path')
    reel.add_argument('--script-version', type=int, required=True)
    preview = commands.add_parser('preview')
    preview.add_argument('job')
    preview.add_argument('path')
    preview.add_argument('--run-id', required=True)
    args = parser.parse_args()
    try:
        portal = Portal()
        if args.command == 'list':
            result = [{k: j[k] for k in ('id', 'title', 'state', 'script_revision', 'approved_script_revision')} for j in portal.list()]
        elif args.command == 'sync':
            result = [portal.pull(j['id']) for j in portal.list() if j['state'] not in ('draft', 'delivered')]
        elif args.command == 'pull':
            result = portal.pull(args.job)
        elif args.command == 'show':
            result = portal.get(args.job)
        elif args.command == 'script':
            result = portal.script(args.job, args.path)
        elif args.command == 'preview':
            result = portal.preview(args.job, args.path, args.run_id)
        else:
            result = portal.reel(args.job, args.path, args.script_version)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (AppError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(str(exc) if isinstance(exc, AppError) else 'No se pudo completar la operación local. Revisá archivos y herramientas.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
