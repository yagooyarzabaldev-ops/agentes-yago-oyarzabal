"""Per-request editorial choices and local-first music resolution, without paid APIs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.parse

from .config import AppError
from .store import file_digest, write_json


def requirements(job):
    value = job.get('production_requirements')
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise AppError('Las indicaciones de producción no son válidas.')
    result = {'version': 1, 'duration_seconds': value.get('duration_seconds'),
              'music': {}, 'footage': {}, 'visual': {}}
    for section, keys in (('music', ('mode', 'instructions', 'genre', 'source_url', 'source_name', 'source_asset_id')),
                          ('footage', ('before_notes', 'result_notes', 'moments_notes')),
                          ('visual', ('ambience_notes', 'reference_usage'))):
        data = value.get(section) or {}
        if not isinstance(data, dict):
            raise AppError('Las indicaciones de producción no son válidas.')
        for key in keys:
            text = data.get(key, '')
            if not isinstance(text, str) or len(text) > 4000:
                raise AppError('Una indicación de producción no tiene un formato válido.')
            result[section][key] = text.strip()
    music = result['music']
    music['mode'] = music['mode'] or 'default'
    if music['mode'] not in ('default', 'custom'):
        raise AppError('La selección de música no es válida.')
    # Legacy free-text requests must not silently receive the default track.
    text = str(job.get('brief') or '')
    musical_request = re.search(r'\bcumbia\b|\b(?:música|musica|tema|canción|cancion|track)\s+(?:de|del|tipo|estilo)\s+(?!(?:fondo|perfil|yago|siempre)\b)\S+', text, re.I)
    if musical_request and music['mode'] == 'default':
        music.update(mode='custom', instructions=music['instructions'] or text[:4000])
    if any(music.get(key) for key in ('source_url', 'source_name', 'source_asset_id', 'genre')):
        music['mode'] = 'custom'
    return result


def public_music_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port not in (None, 443):
            return False
        if host in ('instagram.com', 'www.instagram.com'):
            return bool(re.fullmatch(r'/(?:[A-Za-z0-9_.]+/)?(?:reel|reels|p)/[A-Za-z0-9_-]+/?', parsed.path))
        if host == 'youtu.be':
            return bool(re.fullmatch(r'/[A-Za-z0-9_-]{11}/?', parsed.path))
        if host in ('youtube.com', 'www.youtube.com', 'm.youtube.com'):
            return (parsed.path == '/watch' and bool(re.fullmatch(r'[A-Za-z0-9_-]{11}', urllib.parse.parse_qs(parsed.query).get('v', [''])[0]))) or bool(re.fullmatch(r'/shorts/[A-Za-z0-9_-]{11}/?', parsed.path))
    except (ValueError, TypeError):
        pass
    return False


def collect_music(job, files, local_paths, directory, runner=subprocess.run):
    """Use this job's uploaded/cached source before any public download.

    Public downloads are limited to an explicit track URL, without cookies,
    account credentials, playlists, searches or user-controlled executable paths.
    """
    choice = requirements(job)['music']
    if choice['mode'] == 'default':
        return None
    candidates = [item for item in files if item.get('kind') == 'source' and item.get('state') == 'ready'
                  and Path(str(item.get('name', ''))).suffix.lower() in ('.mp3', '.m4a', '.wav', '.flac', '.aac', '.ogg')]
    if choice['source_asset_id']:
        candidates = [item for item in candidates if item.get('id') == choice['source_asset_id']]
    elif choice['source_name']:
        candidates = [item for item in candidates if item.get('name') == choice['source_name']]
    else:
        candidates = []
    if choice['source_asset_id'] or choice['source_name']:
        if len(candidates) != 1:
            raise AppError('La música elegida debe coincidir con un único archivo de audio adjunto.')
        item = candidates[0]
        matches = [Path(path) for path in local_paths if Path(path).stem == item['id']]
        if len(matches) != 1 or not matches[0].is_file():
            raise AppError('La música adjunta todavía no está disponible localmente.')
        path = matches[0]
        return {'path': str(path), 'sha256': file_digest(path), 'asset_id': item['id'],
                'selection': 'uploaded', 'source_url': '', 'instructions': choice['instructions'], 'genre': choice['genre']}
    url = choice['source_url']
    if not public_music_url(url):
        raise AppError('El pedido requiere otra música: falta el audio adjunto o un enlace público a un tema concreto de Instagram o YouTube. No se usó la música predeterminada.')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(url.encode()).hexdigest()[:24]
    manifest = directory / (key + '.json')
    if manifest.is_file():
        try:
            cached = json.loads(manifest.read_text(encoding='utf-8'))
            path = directory / cached['file']
            if path.parent.resolve() == directory.resolve() and path.is_file() and not path.is_symlink() and file_digest(path) == cached['sha256']:
                return {'path': str(path), 'sha256': cached['sha256'], 'selection': 'public_track_cache',
                        'source_url': url, 'instructions': choice['instructions'], 'genre': choice['genre']}
        except (OSError, ValueError, KeyError, TypeError):
            pass
    executable = shutil.which('yt-dlp')
    if not executable:
        raise AppError('No está disponible la descarga local de la música. Adjuntá el tema para conservar tu elección.')
    output = directory / (key + '.%(ext)s')
    try:
        result = runner([executable, '--ignore-config', '--no-playlist', '--no-progress', '--no-warnings',
                         '--no-write-info-json', '--no-write-thumbnail', '--max-filesize', '100M',
                         '--socket-timeout', '20', '--retries', '1', '--extractor-retries', '1',
                         '--format', 'bestaudio/best', '--output', str(output), '--', url],
                        capture_output=True, timeout=180,
                        env={key: value for key, value in os.environ.items()
                             if key.upper() in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA')})
    except (OSError, subprocess.SubprocessError):
        raise AppError('No se pudo recuperar la música pública elegida. Se conserva el pedido sin sustituir el tema.') from None
    candidates = [path for path in directory.glob(key + '.*') if path.suffix.lower() in ('.m4a', '.mp3', '.webm', '.mp4', '.ogg', '.opus', '.wav')
                  and path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 100 * 1024 * 1024]
    if result.returncode or len(candidates) != 1:
        raise AppError('La música elegida no pudo descargarse como un archivo completo. Adjuntá el tema; no se sustituyó por otro.')
    path = candidates[0]
    sha = file_digest(path)
    write_json(manifest, {'file': path.name, 'sha256': sha, 'source_url': url})
    return {'path': str(path), 'sha256': sha, 'selection': 'public_track', 'source_url': url,
            'instructions': choice['instructions'], 'genre': choice['genre']}
