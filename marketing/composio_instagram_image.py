"""Static JPEG publication through the same Composio guards and staging as Reels."""
from __future__ import annotations

import re
import urllib.parse
from pathlib import Path

from .composio_instagram import InstagramPublisher
from .config import AppError
from .instagram_reference import inspect_media
from .store import digest, file_digest, now


class InstagramImagePublisher(InstagramPublisher):
    def _source_path(self):
        return Path(self.package['image'])

    def _validate_media(self):
        path = self._source_path()
        if not path.is_file() or path.suffix.lower() not in ('.jpg', '.jpeg') or not 0 < path.stat().st_size <= 8 * 1024 * 1024:
            raise AppError('Instagram requiere una imagen JPEG de hasta 8 MiB.')
        media = inspect_media(path, 'image')
        if not .8 <= media['width'] / media['height'] <= 1.91:
            raise AppError('La imagen queda fuera del aspecto admitido para una publicación de feed.')

    def snapshot(self):
        p = self.package
        required = ('image', 'caption_file', 'account', 'instagram_user_id', 'username', 'is_ai_generated')
        if any(key not in p for key in required):
            raise AppError('Paquete incompleto: se requieren imagen, copy, cuenta, identidad y etiqueta IA.')
        if p.get('demo') or not isinstance(p['account'], str) or not p['account'].strip():
            raise AppError('La publicación necesita una cuenta explícita y un paquete real.')
        if not re.fullmatch(r'\d+', str(p['instagram_user_id'])) or not re.fullmatch(r'[\w.]{1,30}', p['username']):
            raise AppError('Identidad de Instagram inválida.')
        if type(p['is_ai_generated']) is not bool or not re.fullmatch(r'v\d+\.\d+', p.get('api_version', 'v21.0')):
            raise AppError('Etiqueta IA o versión de API inválida.')
        self._validate_media()
        caption = Path(p['caption_file']).read_text(encoding='utf-8-sig').strip()
        if not caption or len(caption) > 2200 or len(re.findall(r'(?<!\w)#\w+', caption)) > 30:
            raise AppError('Copy vacío o fuera de los límites de Instagram.')
        snap = {key: p[key] for key in ('account', 'username', 'is_ai_generated')}
        snap.update(instagram_user_id=str(p['instagram_user_id']), image_sha256=file_digest(p['image']),
                    caption_file_sha256=file_digest(p['caption_file']), caption=caption,
                    api_version=p.get('api_version', 'v21.0'), media_type='IMAGE', visibility='public')
        snap['fingerprint'] = digest(snap)
        return snap

    def _container_body(self, snap):
        return {'image_url': self._stage(snap, 'image'), 'caption': snap['caption'], 'is_ai_generated': snap['is_ai_generated']}

    def _verify(self, snap, record):
        media = self._request(snap, record['media_id'] + '?fields=id,username,caption,permalink,media_type,is_ai_generated')
        expected = {'id': record['media_id'], 'username': snap['username'], 'caption': snap['caption'],
                    'media_type': 'IMAGE', 'is_ai_generated': snap['is_ai_generated']}
        if any(media.get(k) != value for k, value in expected.items()):
            raise AppError('La imagen publicada no coincide con el paquete; no se repetirá la publicación.')
        link = urllib.parse.urlsplit(media.get('permalink', ''))
        if link.scheme != 'https' or link.hostname not in ('www.instagram.com', 'instagram.com'):
            raise AppError('Instagram no devolvió un enlace verificable.')
        record.update(state='published_verified', published_url=media['permalink'], verification_pending=False,
                      verification=media, verified_at=now())
        self._save(record)
