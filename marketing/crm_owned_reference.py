"""Read-only fallback for exact permalinks owned by the connected Instagram account.

Uses the existing Composio session. Does not read cookies, import credentials, read
other accounts, publish, or treat a cached signed URL as a fresh API verification.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.parse
import uuid
from pathlib import Path

from .composio_instagram import CLI_ROOT, private_path
from .config import AppError
from .instagram_reference import MAX_ITEMS, ReferenceError, canonical_url, media_url
from .store import write_json


class OwnedInstagramReadAPI:
    def __init__(self, options, directory):
        self.options = options
        self.directory = private_path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def get(self, resource, fields, after=None):
        version = self.options.get('api_version', 'v21.0')
        account = self.options.get('account')
        if (not isinstance(account, str) or not account.strip() or not re.fullmatch(r'v\d+\.\d+', version)
                or not re.fullmatch(r'(?:me|\d+)(?:/media|/children)?', resource)
                or not re.fullmatch(r'[a-z_,]+', fields)
                or after is not None and (not isinstance(after, str) or not 1 <= len(after) <= 2048
                                          or not re.fullmatch(r'[A-Za-z0-9_+/=.-]+', after))):
            raise AppError('Consulta de medios propios fuera del contrato de lectura.')
        query = {'fields': fields}
        if after is not None:
            query['after'] = after
        url = f'https://graph.instagram.com/{version}/{resource}?' + urllib.parse.urlencode(query)
        executable = CLI_ROOT / 'composio-windows-x64/composio.exe'
        if not executable.is_file():
            raise AppError('Falta la CLI local de Composio existente.')
        env = {**os.environ, 'COMPOSIO_CACHE_DIR': str(CLI_ROOT / 'config'),
               'COMPOSIO_SESSION_DIR': str(CLI_ROOT / 'sessions'), 'COMPOSIO_CLI_TELEMETRY_DISABLED': '1'}
        call_id = uuid.uuid4().hex
        try:
            result = subprocess.run([str(executable), 'proxy', url, '--toolkit', 'instagram',
                                     '--account', account, '-X', 'GET'], env=env, capture_output=True,
                                    text=True, encoding='utf-8', errors='replace', timeout=90)
        except subprocess.SubprocessError:
            raise AppError('La lectura autorizada de Instagram no pudo confirmarse.') from None
        (self.directory / f'{call_id}.log').write_text(result.stdout + '\n' + result.stderr, encoding='utf-8')
        try:
            document = json.loads(result.stdout)
        except ValueError:
            raise AppError('Composio no devolvió una lectura válida de Instagram.') from None
        if result.returncode or not isinstance(document, dict) or document.get('error') or document.get('successful') is False:
            raise AppError('Composio no confirmó la lectura autorizada de Instagram.')
        return document


class ComposioOwnedReference:
    def __init__(self, options, *, api_factory=OwnedInstagramReadAPI):
        self.options, self.api_factory = options, api_factory

    def __call__(self, url, directory):
        expected_url = canonical_url(url)
        api = self.api_factory(self.options, Path(directory) / 'composio-read')
        identity = api.get('me', 'user_id,username,account_type')
        if (str(identity.get('user_id')) != str(self.options.get('instagram_user_id'))
                or identity.get('username') != self.options.get('username')
                or identity.get('account_type') not in ('MEDIA_CREATOR', 'BUSINESS')):
            raise ReferenceError('own_identity_mismatch', 'La conexión no corresponde a la cuenta propia configurada.')
        account_id = str(identity['user_id'])
        found, cursor, visited = None, None, set()
        # Bound account reads; never fetch an arbitrary next URL supplied by Meta.
        for _ in range(10):
            page = api.get(account_id + '/media', 'id,media_type,media_url,permalink,caption', cursor)
            rows = page.get('data')
            if not isinstance(rows, list):
                raise ReferenceError('own_media_invalid', 'Instagram no devolvió la lista de medios propios.')
            for row in rows:
                try:
                    permalink = canonical_url(row.get('permalink'))
                except (AttributeError, ReferenceError):
                    continue
                if permalink == expected_url:
                    found = row
                    break
            if found:
                break
            paging = page.get('paging', {})
            if not paging.get('next'):
                break
            cursor = paging.get('cursors', {}).get('after')
            if not isinstance(cursor, str) or cursor in visited:
                raise ReferenceError('own_pagination_invalid', 'No se pudo continuar la lista de medios propios.')
            visited.add(cursor)
        if not found:
            raise ReferenceError('not_owned_reference', 'El enlace no figura entre los medios propios verificados por Composio.')
        if not re.fullmatch(r'\d+', str(found.get('id', ''))):
            raise ReferenceError('own_media_invalid', 'Instagram devolvió un identificador de medio inválido.')
        caption = str(found.get('caption') or '')[:12000]
        if found.get('media_type') == 'CAROUSEL_ALBUM':
            items, cursor, visited = [], None, set()
            while True:
                page = api.get(str(found['id']) + '/children', 'id,media_type,media_url', cursor)
                rows = page.get('data')
                if not isinstance(rows, list) or not rows:
                    raise ReferenceError('own_collection_invalid', 'Faltan elementos del carrusel propio.')
                items.extend(self.item(row, caption) for row in rows)
                if len(items) > MAX_ITEMS:
                    raise ReferenceError('unsupported_collection', 'El carrusel supera el límite de elementos.')
                paging = page.get('paging', {})
                if not paging.get('next'):
                    break
                cursor = paging.get('cursors', {}).get('after')
                if not isinstance(cursor, str) or cursor in visited:
                    raise ReferenceError('own_pagination_invalid', 'No se pudieron recuperar todos los elementos del carrusel.')
                visited.add(cursor)
            if len(items) < 2:
                raise ReferenceError('own_collection_invalid', 'El carrusel no incluye todos sus elementos.')
            selected = {'kind': 'carousel', 'items': items, 'caption': caption}
        else:
            selected = self.item(found, caption)
        write_json(Path(directory) / 'authorized-source.json', {
            'method': 'composio_owned_media', 'account_id': account_id, 'username': identity['username'],
            'media_id': found['id'], 'permalink': expected_url, 'source': selected})
        return dict(selected, acquisition='composio_owned_media')

    @staticmethod
    def item(row, caption):
        if not isinstance(row, dict) or row.get('media_type') not in ('IMAGE', 'VIDEO'):
            raise ReferenceError('own_media_invalid', 'El medio propio no es una imagen o un video completo.')
        url = media_url(row.get('media_url'), resolve=False)
        kind = 'image' if row['media_type'] == 'IMAGE' else 'reel'
        return {'kind': kind, 'url': url, 'extension': 'jpg' if kind == 'image' else 'mp4', 'caption': caption}
