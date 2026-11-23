"""Public Pinterest preview retrieval, without session cookies or service credentials."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

from .store import write_json


def allowed(url, image=False):
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or '').lower()
    if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port not in (None, 443):
        return False
    if image:
        return host == 'pinimg.com' or host.endswith('.pinimg.com')
    return host in ('pin.it', 'pinterest.com', 'www.pinterest.com') or host.endswith('.pinterest.com')


class RestrictedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed(newurl) and not allowed(newurl, image=True):
            raise ValueError('El destino de la referencia no está admitido.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class PreviewParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.image = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == 'meta' and attributes.get('property', '').lower() == 'og:image':
            candidate = attributes.get('content', '')
            if allowed(candidate, image=True):
                self.image = candidate


def fetch_public(url, limit):
    if not allowed(url) and not allowed(url, image=True):
        raise ValueError('Referencia no admitida para descarga pública.')
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (compatible; InfiniteProcessReferencePreview/1.0)'})
    with urllib.request.build_opener(RestrictedRedirect()).open(request, timeout=20) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError('La referencia supera el tamaño permitido.')
        return data


def collect(references, directory, fetcher=fetch_public):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    result, notes = [], []
    for ref in references:
        url = ref.get('url', '')
        if not allowed(url):
            notes.append({'url': url, 'status': 'link_only', 'reason': 'Se conserva el enlace; la vista previa automática solo consulta Pinterest público.'})
            continue
        filename = hashlib.sha256(url.encode()).hexdigest()[:24]
        metadata = directory / (filename + '.json')
        try:
            if metadata.is_file():
                cached = json.loads(metadata.read_text(encoding='utf-8'))
                target = directory / cached['file']
                if target.parent.resolve() == directory.resolve() and target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == cached['sha256']:
                    result.append({'path': str(target), 'source_url': url, 'note': ref.get('note', '')})
                    continue
            parser = PreviewParser()
            parser.feed(fetcher(url, 2 * 1024 * 1024).decode('utf-8', errors='replace'))
            if not parser.image:
                raise ValueError('El enlace no expone una imagen de referencia pública.')
            data = fetcher(parser.image, 15 * 1024 * 1024)
            suffix = '.jpg' if data[:3] == b'\xff\xd8\xff' else '.png' if data[:8] == b'\x89PNG\r\n\x1a\n' else '.webp' if data[:4] == b'RIFF' and data[8:12] == b'WEBP' else None
            if not suffix:
                raise ValueError('No se recibió una imagen compatible.')
            target = directory / (filename + suffix)
            target.write_bytes(data)
            write_json(metadata, {'file': target.name, 'source_url': url, 'preview_url': parser.image, 'sha256': hashlib.sha256(data).hexdigest(), 'reference_only': True})
            result.append({'path': str(target), 'source_url': url, 'note': ref.get('note', '')})
        except (ValueError, OSError, urllib.error.URLError):
            notes.append({'url': url, 'status': 'unavailable', 'reason': 'La referencia pública no pudo recuperarse; conservar el enlace y pedir imagen adjunta si es necesaria.'})
    write_json(directory / 'references-status.json', notes)
    return result, notes
