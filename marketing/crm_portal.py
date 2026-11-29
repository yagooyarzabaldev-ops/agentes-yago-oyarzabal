"""Private, organization-scoped CRM transport; never uses the normal portal queue."""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

from .config import AppError
from .portal import Portal, validate_id
from .store import file_digest, write_json

PREFIX = '/api/integrations/crm/production'


class CrmPortal(Portal):
    def __init__(self, root=None, config_path=None):
        super().__init__(root=root)
        self.root = self.config.runtime / 'crm-content'
        path = Path(config_path) if config_path else self.config.runtime / 'crm-content.private.json'
        try:
            self.options = json.loads(path.read_text(encoding='utf-8-sig'))
            self.organization = validate_id(self.options['organizationId'])
        except (OSError, ValueError, KeyError, TypeError):
            raise AppError('Falta activar la conexión CRM en runtime/crm-content.private.json.') from None

    def request(self, path, data=None, method=None, raw=None, *, run_id=None):
        if not path.startswith('/') or '..' in path or '\\' in path or '://' in path:
            raise AppError('Ruta CRM inválida.')
        payload = raw if raw is not None else json.dumps(data).encode() if data is not None else None
        headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json',
                   'x-crm-organization-id': self.organization, 'User-Agent': 'InfiniteProcess-CRMProducer/1.0'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        elif raw is not None:
            headers['Content-Type'] = 'application/octet-stream'
        if run_id is not None:
            headers['x-crm-run-id'] = validate_id(run_id)
        req = urllib.request.Request(self.url + PREFIX + path, data=payload, headers=headers, method=method)
        try:
            return self.opener.open(req, timeout=90)
        except urllib.error.HTTPError as exc:
            # Error body can contain internal details. Never echo tokens/URLs into user text.
            raise AppError(f'CRM Reels rechazó la operación (HTTP {exc.code}).') from None
        except urllib.error.URLError:
            raise AppError('No se pudo confirmar la operación con CRM Reels; no se repite una escritura incierta.') from None

    def get(self, job_id):
        return self.call('/jobs/' + validate_id(job_id))

    def list(self):
        return self.call('/jobs')['jobs']

    def operation(self, job, action, run_id, **body):
        return self.call(f"/jobs/{validate_id(job['id'])}/{action}",
                         {'runId': validate_id(run_id), 'revision': job['revision'], **body})

    def upload(self, job_id, run_id, kind, path, expected_sha):
        job_id, run_id = validate_id(job_id), validate_id(run_id)
        path = Path(path)
        mime = {'.mp4': 'video/mp4', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}.get(path.suffix.lower())
        if kind not in ('image', 'reel', 'thumbnail', 'carousel') or not mime or not path.is_file() or file_digest(path) != expected_sha:
            raise AppError('El archivo CRM no coincide con la entrega revisada.')
        legacy_receipt = self.root / job_id / f'upload-{run_id}-{kind}.json'
        receipt_path = self.root / job_id / f'upload-{run_id}-{kind}-{expected_sha[:20]}.json'
        if legacy_receipt.is_file():
            receipt = json.loads(legacy_receipt.read_text(encoding='utf-8'))
            if receipt.get('sha256') == expected_sha:
                receipt_path = legacy_receipt
        if receipt_path.is_file():
            receipt = json.loads(receipt_path.read_text(encoding='utf-8'))
            if receipt.get('state') != 'verified' or receipt.get('sha256') != expected_sha:
                raise AppError('Hay una carga pendiente o incierta; no se crea otro archivo.')
            return receipt['assetId']
        write_json(receipt_path, {'state': 'creating', 'sha256': expected_sha})
        target = self.call(f'/jobs/{job_id}/files', {'runId': run_id, 'kind': kind, 'name': path.name,
                                                  'size': path.stat().st_size, 'mime': mime})
        asset_id = validate_id(target.get('id') or target.get('assetId'))
        chunk_size = target.get('chunkSize', 8 * 1024 * 1024)
        if type(chunk_size) is not int or not 1 <= chunk_size <= 8 * 1024 * 1024:
            raise AppError('Tamaño de bloque CRM inválido.')
        write_json(receipt_path, {'state': 'uploading', 'sha256': expected_sha, 'assetId': asset_id})
        with path.open('rb') as stream:
            part = 0
            while block := stream.read(chunk_size):
                part += 1
                with self.request(f'/files/{asset_id}/parts/{part}', method='PUT', raw=block, run_id=run_id) as response:
                    json.load(response)
        self.call(f'/files/{asset_id}/complete', {'runId': run_id})
        remote_hash = hashlib.sha256()
        total = 0
        with self.request(f'/jobs/{job_id}/files/{asset_id}') as response:
            while block := response.read(1024 * 1024):
                total += len(block)
                if total > path.stat().st_size:
                    raise AppError('El archivo remoto excede la entrega revisada.')
                remote_hash.update(block)
        if total != path.stat().st_size or remote_hash.hexdigest() != expected_sha or file_digest(path) != expected_sha:
            raise AppError('La carga CRM no conserva el archivo revisado.')
        write_json(receipt_path, {'state': 'verified', 'sha256': expected_sha, 'assetId': asset_id})
        return asset_id
