"""Host-only selection of audited, owned CRM illustrations; never scans client storage."""
from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import unicodedata
from pathlib import Path, PurePosixPath

from PIL import Image

from .config import AppError
from .store import file_digest

CATALOG_PATH = 'production/crm-asset-library.json'
REGISTRY_NAME = 'production-assets.json'
# Extending this set requires an ownership/provenance audit, not a job instruction.
OWNED_COLLECTION_ROOTS = frozenset({'entregas/portal-agentes-15s-20261123'})
MAX_IMAGE_BYTES = 16 * 1024 * 1024
SHA256 = re.compile(r'[0-9a-f]{64}')
IDENTIFIER = re.compile(r'[a-z0-9][a-z0-9-]{0,79}')


def checked_path(root, relative):
    """Reject traversal, alternate streams, symlinks and Windows junctions at every level."""
    if (not isinstance(relative, str) or not relative or '\\' in relative or ':' in relative
            or '\x00' in relative or relative.startswith('/')
            or any(part in ('', '.', '..') for part in relative.split('/'))):
        raise AppError('Ruta inválida en la biblioteca de originales CRM.')
    base = Path(root).absolute()
    target = base.joinpath(*PurePosixPath(relative).parts)
    for path in (*base.parents, base):
        if _linked(path):
            raise AppError('La biblioteca CRM no admite enlaces ni junctions.')
    current = base
    for part in PurePosixPath(relative).parts:
        current = current / part
        if _linked(current):
            raise AppError('La biblioteca CRM no admite enlaces ni junctions.')
    if not target.resolve().is_relative_to(base.resolve()):
        raise AppError('La biblioteca CRM salió de su carpeta permitida.')
    return target


def _linked(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _read_bytes(root, relative, *, expected=None, maximum=1024 * 1024):
    path = checked_path(root, relative)
    if not path.is_file() or not 1 <= path.stat().st_size <= maximum:
        raise AppError('Falta un archivo permitido de la biblioteca CRM o supera su límite.')
    with path.open('rb') as stream:
        data = stream.read(maximum + 1)
    checked_path(root, relative)
    if len(data) > maximum or expected is not None and hashlib.sha256(data).hexdigest() != expected:
        raise AppError('Cambió la huella de un original o su procedencia CRM.')
    return data


def _json(data):
    try:
        result = json.loads(data.decode('utf-8-sig'))
    except (ValueError, UnicodeError):
        raise AppError('Registro inválido en la biblioteca CRM.') from None
    if not isinstance(result, dict):
        raise AppError('Registro inválido en la biblioteca CRM.')
    return result


def load_catalog(root):
    path = checked_path(root, CATALOG_PATH)
    if not path.exists():
        return None, None
    data = _read_bytes(root, CATALOG_PATH)
    value = _json(data)
    if value.get('version') != 1 or not isinstance(value.get('collections'), list):
        raise AppError('Versión o colecciones inválidas en el catálogo CRM.')
    return value, hashlib.sha256(data).hexdigest()


def _normal(value):
    return re.sub(r'[^a-z0-9]+', ' ', ''.join(c for c in unicodedata.normalize('NFKD', str(value).lower())
                                           if not unicodedata.combining(c))).strip()


def _select_theme(collection, job, review):
    # Match each input separately: unrelated words in two documents cannot combine.
    texts = [job.get('instructions', ''), (review or {}).get('idea', '')]
    requested = ' ' + _normal(job.get('instructions', '')) + ' '
    if any(' ' + _normal(phrase) + ' ' in requested for phrase in collection.get('exclude_phrases', [])):
        return None
    themes = collection.get('themes')
    if not isinstance(themes, list) or not themes:
        raise AppError('Falta el criterio temático explícito de la biblioteca CRM.')
    # The user's current concept takes precedence over the source's observed topic.
    for text in texts:
        if not isinstance(text, str):
            continue
        normalized = ' ' + _normal(text) + ' '
        for theme in themes:
            groups = theme.get('match_all_groups')
            if not isinstance(groups, list) or not groups or any(not isinstance(g, list) or not g for g in groups):
                raise AppError('Falta el criterio temático explícito de la biblioteca CRM.')
            if all(any(' ' + _normal(term) + ' ' in normalized for term in group) for group in groups):
                return theme
    return None


def _reference_hashes(source):
    if not isinstance(source, dict):
        return set()
    hashes = {source.get('sha256')}
    for child in [*source.get('frames', []), *source.get('items', [])]:
        hashes.update(_reference_hashes(child))
    return hashes


def _collection_assets(root, collection, forbidden, theme):
    base = collection.get('source_root')
    if (base not in OWNED_COLLECTION_ROOTS or collection.get('owner') != 'Infinite Process / Yago Oyarzabal'
            or collection.get('authorization') != 'owned_resources_reuse'
            or collection.get('generator') != 'image_gen.imagegen'
            or collection.get('visual_review', {}).get('status') != 'performed'):
        raise AppError('La colección CRM no tiene origen propio auditado y permitido.')
    collection_id = collection.get('id', '')
    if not isinstance(collection_id, str) or not IDENTIFIER.fullmatch(collection_id):
        raise AppError('Identificador inválido de colección CRM.')
    provenance_sha = collection.get('provenance_sha256', '')
    prompts_sha = collection.get('prompts_sha256', '')
    if not SHA256.fullmatch(provenance_sha) or not SHA256.fullmatch(prompts_sha):
        raise AppError('Faltan las huellas de procedencia de la biblioteca CRM.')
    provenance = _json(_read_bytes(root, base + '/output/procedencia.json', expected=provenance_sha))
    prompts = _json(_read_bytes(root, base + '/image-prompts.json', expected=prompts_sha))
    if prompts.get('generator') != 'image_gen.imagegen':
        raise AppError('La procedencia no acredita el generador de los originales CRM.')
    original_rows = provenance.get('images', [])
    prompt_rows = prompts.get('images', [])
    entries = collection.get('assets')
    if not isinstance(entries, list) or not entries:
        raise AppError('La colección CRM no enumera originales reales.')
    prepared, seen_ids, seen_hashes = [], set(), set()
    for entry in entries:
        image_id, relative, sha = entry.get('image_id', ''), entry.get('path', ''), entry.get('sha256', '')
        if (not IDENTIFIER.fullmatch(image_id) or image_id in seen_ids or not SHA256.fullmatch(sha)
                or sha in seen_hashes or sha in forbidden or not re.fullmatch(r'assets/[0-9]{2}\.png', relative)):
            raise AppError('Original CRM duplicado, inválido o tomado de una referencia.')
        originals = [row for row in original_rows if row.get('path') == relative and row.get('sha256') == sha]
        prompt = [row for row in prompt_rows if row.get('path') == relative]
        if len(originals) != 1 or len(prompt) != 1 or not isinstance(prompt[0].get('prompt'), str):
            raise AppError('El original CRM no coincide con sus registros de procedencia.')
        prompt_sha = hashlib.sha256(prompt[0]['prompt'].encode('utf-8')).hexdigest()
        if prompt_sha != entry.get('prompt_sha256'):
            raise AppError('Cambió el prompt registrado del original CRM.')
        purpose = theme.get('purpose_by_image_id', {}).get(image_id, entry.get('purpose'))
        for value in (purpose, entry.get('visual_description')):
            if not isinstance(value, str) or len(value.strip()) < 20:
                raise AppError('Falta justificar el uso narrativo del original CRM.')
        data = _read_bytes(root, base + '/' + relative, expected=sha, maximum=MAX_IMAGE_BYTES)
        try:
            with Image.open(io.BytesIO(data)) as picture:
                if (picture.format != 'PNG' or list(picture.size) != entry.get('dimensions')
                        or min(picture.size) < 640 or max(picture.size) > 8192):
                    raise AppError('El original CRM no tiene las dimensiones o formato auditados.')
                picture.verify()
        except (OSError, ValueError):
            raise AppError('El original CRM no es un PNG válido.') from None
        metadata = {
            'image_id': image_id, 'path': f'assets-originales/{image_id}.png', 'sha256': sha,
            'origin': 'owned_imagegen_library', 'generator': 'image_gen.imagegen',
            'collection_id': collection_id, 'source_path': base + '/' + relative,
            'provenance_sha256': provenance_sha, 'prompt_sha256': prompt_sha,
            'purpose': purpose, 'visual_description': entry['visual_description'],
            'selection_theme': theme['id'],
        }
        prepared.append((metadata, data))
        seen_ids.add(image_id)
        seen_hashes.add(sha)
    return prepared


def prepare_original_assets(root, workspace, job, review, source, run_id):
    """Copy an audited selection once, before the immutable production brief is signed."""
    workspace = Path(workspace).absolute()
    registry = checked_path(workspace.parent, REGISTRY_NAME)
    destination = checked_path(workspace, 'assets-originales')
    if registry.exists() or destination.exists():
        raise AppError('La selección de originales CRM ya existe; se conserva su evidencia.')
    catalog, catalog_sha = load_catalog(root)
    selected = []
    for collection in (catalog or {}).get('collections', []):
        theme = _select_theme(collection, job, review)
        if theme:
            selected.append((collection, theme))
    if len(selected) > 1:
        raise AppError('La selección de originales CRM es ambigua; requiere criterio editorial.')
    prepared = _collection_assets(root, selected[0][0], _reference_hashes(source), selected[0][1]) if selected else []
    status = 'selected' if prepared else 'unavailable' if catalog is None else 'not_relevant'
    reason = (selected[0][1]['selection_reason'] if prepared else
              'No hay una colección propia pertinente disponible; no inventar originales ni reemplazarlos por gráficos nativos.')
    if prepared:
        destination.mkdir()
        for entry, data in prepared:
            target = checked_path(workspace, entry['path'])
            with target.open('xb') as stream:
                stream.write(data)
            if file_digest(checked_path(workspace, entry['path'])) != entry['sha256']:
                raise AppError('Un original CRM cambió durante su copia.')
    originals = [entry for entry, _ in prepared]
    record = {'version': 1, 'job_id': job['id'], 'run_id': run_id, 'catalog_sha256': catalog_sha,
              'status': status, 'reason': reason, 'original_assets': originals}
    with registry.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
    return {'original_assets': originals, 'asset_library': {
        'version': 1, 'status': status, 'reason': reason, 'catalog_sha256': catalog_sha,
        'registry_sha256': file_digest(checked_path(workspace.parent, REGISTRY_NAME))}}
