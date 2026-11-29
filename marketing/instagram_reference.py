"""Fetch an actual public Instagram reference before the untrusted producer sandbox.

Uses existing gallery-dl (images and video) or yt-dlp (video only). No browser
cookies, login workarounds, thumbnail substitutes, remote execution or new AI API.
"""
from __future__ import annotations

import ipaddress
import html
import json
import math
import re
import shutil
import socket
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

from .config import AppError
from .portal_worker import clean_environment
from .store import file_digest, write_json

MAX_BYTES = 250 * 1024 * 1024
MAX_SECONDS = 600
MAX_METADATA = 4 * 1024 * 1024
MAX_ITEMS = 20
PUBLIC_ERROR = 'No pude leer esta publicación de Instagram.'


class ReferenceError(AppError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code
        self.public_message = PUBLIC_ERROR


def canonical_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ReferenceError('invalid_url', 'Referencia de Instagram inválida.')
    try:
        p = urllib.parse.urlsplit(value.strip())
        port = p.port
    except ValueError:
        raise ReferenceError('invalid_url', 'URL inválida.') from None
    if (p.scheme != 'https' or p.hostname not in ('instagram.com', 'www.instagram.com')
            or p.username or p.password or port not in (None, 443)):
        raise ReferenceError('invalid_url', 'Solo se admiten publicaciones HTTPS de Instagram.')
    if re.fullmatch(r'/share/(?:(?:p|r|reel|reels|tv)/)?[A-Za-z0-9_-]{1,128}/?', p.path):
        query = sorted((key, value) for key, value in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
                       if not re.fullmatch(r'igsh|igshid|fbclid|utm_.+', key, re.I))
        return 'https://www.instagram.com' + p.path.rstrip('/') + '/' + ('?' + urllib.parse.urlencode(query) if query else '')
    match = re.fullmatch(r'/(?:[A-Za-z0-9_.]{1,30}/)?(p|reel|reels|tv)/([A-Za-z0-9_-]{1,64})/?', p.path)
    if not match:
        raise ReferenceError('unsupported_url', 'El enlace no identifica una publicación individual.')
    kind = 'reel' if match[1] == 'reels' else match[1]
    return f'https://www.instagram.com/{kind}/{match[2]}/'


class InstagramRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _instagram_destination(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _instagram_destination(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        safe = (parsed.scheme == 'https' and parsed.hostname in ('instagram.com', 'www.instagram.com')
                and not parsed.username and not parsed.password and parsed.port in (None, 443))
    except (TypeError, ValueError):
        safe = False
    if not safe:
        raise ReferenceError('unsafe_redirect', 'Instagram redirigió fuera de su dominio HTTPS.')


def resolve_share(url, opener=None):
    url = canonical_url(url)
    if '/share/' not in url:
        return url
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), InstagramRedirect())
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 InfiniteProcess-CRMReference/1.0'})
    try:
        with opener.open(request, timeout=30) as response:
            _instagram_destination(response.url)
            try:
                resolved = canonical_url(response.url)
                if '/share/' not in resolved:
                    return resolved
            except ReferenceError:
                pass
            content = response.read(MAX_METADATA + 1)
            if len(content) > MAX_METADATA:
                raise ReferenceError('share_unresolved', 'La respuesta del enlace compartido supera el límite.')
            page = content.decode('utf-8', errors='replace')
            # Only publication URLs from canonical/og:url tags are considered. This
            # resolves an address, never substitutes metadata for multimedia analysis.
            for tag in re.findall(r'<(?:link|meta)\b[^>]*>', page, re.I):
                attrs = dict((key.lower(), html.unescape(value)) for key, _, value in
                             re.findall(r'([\w:-]+)\s*=\s*([\"\'])(.*?)\2', tag, re.S))
                candidate = (attrs.get('href') if attrs.get('rel', '').lower() == 'canonical' else
                             attrs.get('content') if attrs.get('property', '').lower() == 'og:url' else None)
                if candidate:
                    resolved = canonical_url(urllib.parse.urljoin(response.url, candidate))
                    if '/share/' not in resolved:
                        return resolved
    except ReferenceError:
        raise
    except (OSError, ValueError) as exc:
        raise ReferenceError('share_unavailable', f'No se resolvió el enlace compartido: {type(exc).__name__}.') from None
    raise ReferenceError('share_unresolved', 'Instagram no devolvió la publicación del enlace compartido.')


def media_url(value, *, resolve=True):
    try:
        p = urllib.parse.urlsplit(value)
        valid = (p.scheme == 'https' and p.hostname and not p.username and not p.password
                 and p.port in (None, 443) and not p.fragment
                 and any(p.hostname.endswith('.' + host) for host in ('cdninstagram.com', 'fbcdn.net')))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ReferenceError('unsafe_media_url', 'El extractor devolvió un destino ajeno a las CDN de Instagram.')
    if resolve:
        addresses = socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ReferenceError('unsafe_media_address', 'La dirección del medio no es pública.')
    return value


class MediaRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        media_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download(url, target):
    media_url(url)
    temporary = target.with_suffix(target.suffix + '.part')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), MediaRedirect())
    req = urllib.request.Request(url, headers={'User-Agent': 'InfiniteProcess-CRMReference/1.0'})
    try:
        with opener.open(req, timeout=30) as response, temporary.open('wb') as output:
            media_url(response.url)
            if int(response.headers.get('Content-Length', 0)) > MAX_BYTES:
                raise ReferenceError('source_too_large', 'La referencia supera 250 MiB.')
            size = 0
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ReferenceError('source_too_large', 'La referencia supera 250 MiB.')
                output.write(chunk)
        if size < 32:
            raise ReferenceError('empty_media', 'El recurso no contiene un medio completo.')
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def find_extractor(name, configured=None):
    if configured:
        path = Path(configured)
        if not path.is_absolute() or not path.is_file():
            raise ReferenceError('extractor_missing', 'La ruta configurada del extractor no existe.')
        return str(path)
    found = shutil.which(name)
    if found:
        return found
    # The existing Windows tool root; no scanning user profiles or browser data.
    candidate = Path('D:/Herramientas/marketing') / name / (name + '.exe')
    return str(candidate) if candidate.is_file() else None


def gallery_media(document):
    if not isinstance(document, list):
        raise ReferenceError('extractor_invalid', 'gallery-dl no devolvió su lista de medios.')
    entries = [x for x in document if isinstance(x, list) and len(x) >= 3 and x[0] == 3]
    if not entries:
        raise ReferenceError('actual_media_missing', 'El extractor no devolvió medios completos.')
    if len(entries) > MAX_ITEMS:
        raise ReferenceError('unsupported_collection', 'La publicación no contiene entre uno y veinte medios completos.')
    items = [_gallery_item(entry) for entry in entries]
    if len(items) == 1:
        return items[0]
    return {'kind': 'carousel', 'items': items, 'caption': items[0]['caption']}


def _gallery_item(entry):
    _, url, data = entry[:3]
    if not isinstance(data, dict):
        raise ReferenceError('extractor_invalid', 'Falta metadata del medio.')
    extension = str(data.get('extension', '')).lower()
    kind = 'reel' if extension in ('mp4', 'webm', 'mov') else 'image' if extension in ('jpg', 'jpeg', 'png', 'webp') else None
    if not kind:
        raise ReferenceError('unsupported_media', 'El medio no es una imagen o un video compatible.')
    media_url(url, resolve=False)
    return {'url': url, 'kind': kind, 'extension': extension, 'caption': str(data.get('description', data.get('caption', '')))[:12000]}


def ytdlp_media(document):
    if not isinstance(document, dict) or document.get('_type') in ('url', 'url_transparent'):
        raise ReferenceError('unsupported_collection', 'yt-dlp no devolvió medios completos.')
    if document.get('_type') == 'playlist' or document.get('entries'):
        entries = document.get('entries')
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_ITEMS:
            raise ReferenceError('unsupported_collection', 'La colección no contiene entre uno y veinte medios completos.')
        items = [ytdlp_media(item) for item in entries]
        if any(item['kind'] != 'reel' for item in items):
            raise ReferenceError('unsupported_collection', 'El extractor devolvió una colección anidada.')
        return items[0] if len(items) == 1 else {'kind': 'carousel', 'items': items, 'caption': str(document.get('description') or '')[:12000]}
    original_formats = document.get('formats') or [document]
    audio_expected = any(isinstance(x, dict) and (x.get('acodec') not in (None, 'none') or x.get('vcodec') == 'none') for x in original_formats)
    formats = [x for x in original_formats if isinstance(x, dict) and x.get('url') and x.get('ext') == 'mp4'
               and x.get('vcodec') not in (None, 'none')
               and x.get('protocol', 'https') in ('https', 'http')]
    if audio_expected:
        formats = [x for x in formats if x.get('acodec') != 'none']
    if not formats:
        raise ReferenceError('actual_video_missing', 'Falta un video completo; una miniatura no sirve como referencia de reel.')
    chosen = max(formats, key=lambda x: (int(x.get('height') or 0), float(x.get('tbr') or 0)))
    media_url(chosen['url'], resolve=False)
    return {'url': chosen['url'], 'kind': 'reel', 'extension': 'mp4', 'audio_expected': audio_expected,
            'caption': str(document.get('description') or '')[:12000]}


def inspect_media(path, expected_kind, runner=subprocess.run):
    if expected_kind == 'image':
        try:
            with Path(path).open('rb') as stream:
                signature = stream.read(12)
        except OSError:
            raise ReferenceError('media_invalid', 'No existe la imagen de referencia.') from None
        if not (signature.startswith(b'\xff\xd8\xff') or signature.startswith(b'\x89PNG\r\n\x1a\n')
                or signature.startswith(b'RIFF') and signature[8:12] == b'WEBP'):
            raise ReferenceError('format_mismatch', 'El archivo no contiene una imagen raster compatible.')
    result = runner(['ffprobe', '-v', 'error', *(['-count_frames'] if expected_kind == 'image' else []),
                     '-show_streams', '-show_format', '-of', 'json', str(path)],
                    capture_output=True, text=True, timeout=60)
    try:
        metadata = json.loads(result.stdout)
        streams = metadata['streams']
        video = next(s for s in streams if s.get('codec_type') == 'video')
        width, height = int(video['width']), int(video['height'])
        raw_duration = metadata.get('format', {}).get('duration', video.get('duration', 0))
        duration = 0 if expected_kind == 'image' else float(raw_duration)
        has_audio = any(s.get('codec_type') == 'audio' for s in streams)
    except (ValueError, KeyError, StopIteration, TypeError):
        raise ReferenceError('media_invalid', 'El archivo descargado no es un medio válido.') from None
    if result.returncode or min(width, height) < 64 or max(width, height) > 16384:
        raise ReferenceError('media_invalid', 'La referencia tiene dimensiones inválidas.')
    image_codecs = ('mjpeg', 'png', 'webp')
    if expected_kind == 'image':
        if (video.get('codec_name') not in image_codecs or has_audio
                or str(video.get('nb_frames', '1')) not in ('1', 'N/A')
                or str(video.get('nb_read_frames', '1')) != '1'):
            raise ReferenceError('format_mismatch', 'La descarga no es una imagen estática.')
    elif (video.get('codec_name') in image_codecs or not math.isfinite(duration) or not 0 < duration <= MAX_SECONDS):
        raise ReferenceError('format_mismatch', 'La descarga no es un video completo de hasta diez minutos.')
    decode = runner(['ffmpeg', '-hide_banner', '-v', 'error', '-xerror', '-i', str(path), '-f', 'null', '-'],
                    capture_output=True, text=True, timeout=180)
    if decode.returncode:
        raise ReferenceError('decode_failed', 'El medio descargado no se decodifica completo.')
    try:
        numerator, denominator = str(video.get('avg_frame_rate', '30/1')).split('/')
        frame_interval = float(denominator) / float(numerator)
    except (ValueError, ZeroDivisionError):
        frame_interval = .1
    try:
        video_duration = float(video.get('duration', duration)) if expected_kind == 'reel' else 0
    except (ValueError, TypeError):
        video_duration = duration
    if not math.isfinite(frame_interval) or frame_interval <= 0:
        frame_interval = .1
    if not math.isfinite(video_duration) or video_duration < 0:
        video_duration = duration
    return {'kind': expected_kind, 'width': width, 'height': height, 'duration': duration, 'hasAudio': has_audio,
            'video_duration': video_duration, 'frame_interval': frame_interval}


def prepare_inspection(path, directory, media, runner=subprocess.run):
    frames = []
    if media['kind'] == 'image':
        frames = [{'path': str(path), 'sha256': file_digest(path), 'seconds': 0}]
    else:
        count = min(80, max(2, math.ceil(media['duration'] / 3)))
        last_frame = max(0, media.get('video_duration', media['duration']) - max(.05, media.get('frame_interval', .1)) - .001)
        times = [i * last_frame / (count - 1) for i in range(count)]
        for index, seconds in enumerate(times):
            target = directory / f'frame-{index:03d}.jpg'
            result = runner(['ffmpeg', '-hide_banner', '-v', 'error', '-y', '-ss', f'{seconds:.3f}', '-i', str(path),
                             '-frames:v', '1', '-vf', 'scale=1024:-2', '-q:v', '3', str(target)],
                            capture_output=True, text=True, timeout=60)
            if result.returncode or not target.is_file() or not target.stat().st_size:
                raise ReferenceError('inspection_failed', 'No se pudieron extraer fotogramas del video.')
            frames.append({'path': str(target), 'sha256': file_digest(target), 'seconds': round(seconds, 3)})
    audio = None
    if media['hasAudio']:
        target = directory / 'reference-audio.wav'
        result = runner(['ffmpeg', '-hide_banner', '-v', 'error', '-y', '-i', str(path), '-vn', '-c:a', 'pcm_s16le', str(target)],
                        capture_output=True, text=True, timeout=120)
        if result.returncode or not target.is_file():
            raise ReferenceError('inspection_failed', 'No se pudo extraer el audio completo del reel.')
        audio = {'path': str(target), 'sha256': file_digest(target)}
    return frames, audio


class InstagramResolver:
    def __init__(self, options=None, *, runner=subprocess.run, downloader=download, share_resolver=resolve_share,
                 authorized_resolver=None):
        self.options = options or {}
        self.runner, self.downloader = runner, downloader
        self.share_resolver = share_resolver
        self.authorized_resolver = authorized_resolver

    def resolve(self, url, directory):
        url = canonical_url(url)
        original_url = url
        if '/share/' in url:
            url = self.share_resolver(url)
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        candidates = [(name, find_extractor(name, self.options.get(name))) for name in ('gallery-dl', 'yt-dlp')]
        errors, selected = [], None
        for name, executable in candidates:
            if not executable:
                continue
            args = ([executable, '--config-ignore', '--no-input', '--no-colors', '--cache-file', ':memory:',
                     '--retries', '1', '--http-timeout', '20', '--dump-json', url] if name == 'gallery-dl' else
                    [executable, '--ignore-config', '--no-cache-dir', '--skip-download',
                     '--dump-single-json', '--no-warnings', '--socket-timeout', '20', '--retries', '1', url])
            try:
                result = self.runner(args, capture_output=True, text=True, encoding='utf-8', errors='replace',
                                     timeout=100, cwd=directory, env=clean_environment())
                # Full signed URLs and provider errors never reach user notifications.
                (directory / (name + '.log')).write_text(result.stderr[:MAX_METADATA], encoding='utf-8')
                if result.returncode or len(result.stdout) > MAX_METADATA:
                    raise ReferenceError('extraction_failed', f'{name} no pudo recuperar el medio público.')
                selected = (gallery_media if name == 'gallery-dl' else ytdlp_media)(json.loads(result.stdout))
                if '/reel/' in url or '/tv/' in url:
                    if selected['kind'] != 'reel':
                        raise ReferenceError('actual_video_missing', 'El reel solo devolvió una imagen de portada.')
                break
            except (AppError, ValueError, OSError, subprocess.SubprocessError) as exc:
                selected = None
                if getattr(exc, 'code', '') == 'unsupported_collection':
                    # A fallback must never silently select one item from a carousel.
                    raise
                errors.append({'extractor': name, 'type': type(exc).__name__, 'detail': str(exc)[:1000]})
        if selected is None and self.authorized_resolver is not None:
            try:
                selected = self.authorized_resolver(url, directory)
                if ('/reel/' in url or '/tv/' in url) and selected['kind'] != 'reel':
                    raise ReferenceError('actual_video_missing', 'El medio autorizado no coincide con el reel solicitado.')
            except (AppError, ValueError, OSError, subprocess.SubprocessError) as exc:
                selected = None
                errors.append({'extractor': 'composio_owned_media', 'type': type(exc).__name__, 'detail': str(exc)[:1000]})
        if selected is None:
            write_json(directory / 'failure.json', {'url': url, 'errors': errors})
            code = 'extractor_missing' if not any(executable for _, executable in candidates) else 'source_unavailable'
            raise ReferenceError(code, 'No hay un extractor disponible para esta referencia pública; revisar las herramientas del host.' if code == 'extractor_missing' else 'No se obtuvo el medio original; consultar failure.json privado.')
        if selected['kind'] == 'carousel':
            items = []
            for index, item in enumerate(selected['items']):
                folder = directory / f'item-{index:02d}'
                folder.mkdir(exist_ok=True)
                items.append(dict(self._download_item(item, original_url, folder), index=index))
                if sum(Path(row['path']).stat().st_size for row in items) > MAX_BYTES:
                    raise ReferenceError('source_too_large', 'El conjunto del carrusel supera 250 MiB.')
            bundle = directory / 'reference-bundle.json'
            write_json(bundle, {'url': original_url, 'items': [{key: item[key] for key in ('index', 'kind', 'sha256')} for item in items]})
            manifest = {'kind': 'carousel', 'url': original_url, 'path': str(bundle), 'sha256': file_digest(bundle),
                        'items': items, 'frames': [dict(frame, itemIndex=item['index']) for item in items for frame in item['frames']],
                        'hasAudio': any(item['hasAudio'] for item in items), 'audio': None,
                        'duration': sum(item['duration'] for item in items), 'caption': selected['caption'],
                        'role': 'reference_only', 'visualReview': False, 'audioReview': False}
        else:
            manifest = self._download_item(selected, original_url, directory)
        manifest['resolvedUrl'] = url
        manifest['acquisition'] = selected.get('acquisition', 'public_extractor')
        write_json(directory / 'source.json', manifest)
        return manifest

    def _download_item(self, selected, url, directory):
        path = directory / ('reference.' + selected['extension'])
        try:
            self.downloader(selected['url'], path)
            if not path.is_file() or not 32 <= path.stat().st_size <= MAX_BYTES:
                raise ReferenceError('media_invalid', 'La descarga quedó vacía o excede el límite.')
            media = inspect_media(path, selected['kind'], self.runner)
            if selected.get('audio_expected') and not media['hasAudio']:
                raise ReferenceError('missing_source_audio', 'El extractor no recuperó el audio presente en la referencia.')
            frames, audio = prepare_inspection(path, directory, media, self.runner)
        except ReferenceError:
            raise
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ReferenceError('source_unavailable', f'Error al recuperar o verificar referencia: {type(exc).__name__}') from None
        manifest = dict(media, url=url, path=str(path), sha256=file_digest(path), frames=frames, audio=audio,
                        caption=selected['caption'], role='reference_only', visualReview=False, audioReview=False)
        return manifest
