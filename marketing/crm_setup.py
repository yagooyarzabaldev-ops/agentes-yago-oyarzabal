"""Activate the existing CRM/content services without copying their credentials.

Run on the Windows production machine, not on a build runner. The CRM creates
and encrypts its own token; only its SHA-256 leaves that container. Existing
portal and Composio sessions stay in their current private locations.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import venv
from pathlib import Path

from .config import AppError, Config
from .composio_instagram import ComposioCLI
from .instagram_reference import find_extractor
from .portal import Portal

EXTRACTOR_PINS = {'gallery-dl': '1.32.21', 'yt-dlp': '2026.11.23'}
COMPOSE = ['docker', 'compose', '-f', 'docker-compose.infinite.yml']
CRM_SCRIPT = '/app/scripts/configure-content-bridge.mjs'


def run_command(command, *, cwd, payload=None, timeout=120, runner=subprocess.run):
    """Never echo command output: it may contain private deployment values."""
    try:
        result = runner(command, cwd=cwd, input=json.dumps(payload) if payload is not None else None,
                        capture_output=True, text=True, encoding='utf-8', errors='replace',
                        timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise AppError('No se pudo completar una etapa local de activación. No se mostraron credenciales.') from None
    if result.returncode:
        raise AppError('Una etapa local rechazó la activación. Revisá el servicio indicado; no se mostraron credenciales.')
    return result.stdout.strip()


def crm_command(crm_root, action, base_url, *, runner=subprocess.run):
    output = run_command(COMPOSE + ['run', '--rm', '--no-deps', '-T', '--entrypoint', 'node', 'app', CRM_SCRIPT],
                         cwd=crm_root, payload={'action': action, 'baseUrl': base_url}, runner=runner)
    try:
        result = json.loads(output)
        if not isinstance(result, dict) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', result['organizationId']):
            raise ValueError()
        if action in ('inspect', 'prepare') and result.get('configured'):
            if not re.fullmatch(r'[a-f0-9]{64}', result.get('tokenSha256', '')):
                raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise AppError('El CRM no devolvió una organización y conexión verificables.') from None
    return result


def write_private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.crm-setup-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def load_options(path):
    if not path.exists():
        return {}
    try:
        result = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (OSError, ValueError):
        raise AppError('La configuración privada CRM existente no es válida; se conservó sin cambios.') from None


def extractor_options(current, tools_root, *, runner=subprocess.run, env_builder=None):
    """Reuse available tools; install only missing ones in a dedicated venv."""
    paths = {}
    for name in EXTRACTOR_PINS:
        found = find_extractor(name, current.get(name))
        if found:
            paths[name] = str(Path(found).resolve())
    missing = [name for name in EXTRACTOR_PINS if name not in paths]
    if missing:
        tools_root = Path(tools_root).resolve()
        scripts = tools_root / ('Scripts' if os.name == 'nt' else 'bin')
        python = scripts / ('python.exe' if os.name == 'nt' else 'python')
        if not python.is_file():
            if tools_root.exists() and any(tools_root.iterdir()):
                raise AppError('La carpeta elegida para extractores contiene otra instalación; se conservó.')
            (env_builder or venv.EnvBuilder(with_pip=True)).create(tools_root)
        run_command([str(python), '-m', 'pip', '--isolated', 'install', '--disable-pip-version-check',
                     '--no-input', '--index-url', 'https://pypi.org/simple',
                     *[f'{name}=={EXTRACTOR_PINS[name]}' for name in missing]],
                    cwd=tools_root, timeout=600, runner=runner)
        for name in missing:
            executable = scripts / (name + ('.exe' if os.name == 'nt' else ''))
            if not executable.is_file():
                raise AppError('No quedó disponible el lector de imágenes y videos de Instagram.')
            paths[name] = str(executable)
    for path in paths.values():
        version = run_command([path, '--version'], cwd=Path(path).parent, runner=runner)
        if not re.fullmatch(r'[0-9][A-Za-z0-9. _+-]{0,79}', version):
            raise AppError('No se pudo verificar la versión de un extractor de Instagram.')
    return paths


def instagram_options(current, cli):
    account = current.get('account', 'yago.oyarzabal')
    version = current.get('api_version', 'v21.0')
    identity = cli.proxy(account, version, 'me?fields=user_id,username,account_type')
    expected_username = current.get('username', 'yago.oyarzabal')
    if (identity.get('username') != expected_username
            or identity.get('account_type') not in ('MEDIA_CREATOR', 'BUSINESS')
            or not re.fullmatch(r'\d+', str(identity.get('user_id', '')))
            or (current.get('instagram_user_id') and str(current['instagram_user_id']) != str(identity['user_id']))):
        raise AppError('La conexión de Composio no corresponde a la cuenta de Instagram esperada.')
    result = {**current, 'account': account, 'api_version': version,
              'instagram_user_id': str(identity['user_id']), 'username': identity['username'],
              'is_ai_generated': current.get('is_ai_generated', True),
              'share_to_feed': current.get('share_to_feed', True)}
    if type(result['is_ai_generated']) is not bool or type(result['share_to_feed']) is not bool:
        raise AppError('La configuración existente de publicación no es válida.')
    return result


def enable_flag(path):
    """Change just this flag, preserving all unrelated environment values."""
    with path.open('r', encoding='utf-8-sig', newline='') as stream:
        text = stream.read()
    newline = '\r\n' if '\r\n' in text else '\n'
    lines = text.splitlines()
    indexes = [i for i, line in enumerate(lines) if re.match(r'^\s*(?:export\s+)?CRM_REELS_ENABLED\s*=', line)]
    if len(indexes) > 1:
        raise AppError('La bandera CRM_REELS_ENABLED está duplicada; no se modificó el entorno.')
    if indexes:
        lines[indexes[0]] = 'CRM_REELS_ENABLED=1'
    else:
        lines.append('CRM_REELS_ENABLED=1')
    value = newline.join(lines) + newline
    if value == text:
        return
    # This local private file already contains the CRM configuration. Never log it.
    fd, name = tempfile.mkstemp(prefix='.crm-env-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
            stream.write(value)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def check_crm_health():
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen('http://127.0.0.1:8094/api/health', timeout=3) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(2)
    raise AppError('El CRM no confirmó su reinicio. La conexión quedó preparada y puede retomarse.')


def verify_existing_image(crm_root, commit):
    if not re.fullmatch(r'[a-f0-9]{40}', commit):
        raise AppError('El commit de imagen verificada no es válido.')
    built = run_command(['docker', 'run', '--rm', '--entrypoint', 'node', 'crm-ia:local', '-p',
                         "require('./.next/required-server-files.json').config.env.NEXT_PUBLIC_BUILD_COMMIT"], cwd=crm_root)
    if built != commit:
        raise AppError('La imagen disponible no corresponde al build verificado; no se desplegó.')


def activate(crm_root, tools_root, *, root=None, verified_image_commit=None):
    config = Config(root=root)
    crm_root = Path(crm_root).resolve()
    for name in ('docker-compose.infinite.yml', '.env.infinite', 'scripts/infinite/configure-content-bridge.ts'):
        if not (crm_root / name).is_file():
            raise AppError('Falta la versión del CRM que incluye el puente de contenido en la carpeta indicada.')
    if not shutil.which('docker'):
        raise AppError('Docker no está disponible en este equipo.')
    portal = Portal(root=config.root)
    options_path = config.runtime / 'crm-content.private.json'
    options = load_options(options_path)
    print('Verificando lectores e identidad de Instagram...', flush=True)
    extractors = extractor_options(options.get('extractors', {}), Path(tools_root))
    instagram = instagram_options(options.get('instagram', {}), ComposioCLI(config.runtime / 'crm-content/setup'))
    print('Construyendo el CRM y aplicando sus migraciones...', flush=True)
    if verified_image_commit:
        verify_existing_image(crm_root, verified_image_commit)
    else:
        source_commit = run_command(['git', 'rev-parse', 'HEAD'], cwd=crm_root)
        if not re.fullmatch(r'[a-f0-9]{40}', source_commit):
            raise AppError('No se pudo identificar la versión del CRM que se desplegará.')
        run_command(COMPOSE + ['build', '--build-arg', f'SOURCE_COMMIT={source_commit}', 'app'], cwd=crm_root, timeout=1800)
    run_command(COMPOSE + ['run', '--rm', '--no-deps', '-T', '--entrypoint', 'node', 'app', '/app/migrate.mjs'],
                cwd=crm_root, timeout=180)
    print('Conectando CRM y Reels con una credencial propia...', flush=True)
    inspected = crm_command(crm_root, 'inspect', portal.url)
    if options.get('organizationId') and options['organizationId'] != inspected['organizationId']:
        raise AppError('La configuración existente pertenece a otra organización; no se reemplazó.')
    connection = crm_command(crm_root, 'prepare', portal.url)
    response = portal.call('/integrations/crm/production/connections',
                           {'organizationId': connection['organizationId'], 'tokenSha256': connection['tokenSha256']})
    if response.get('configured') is not True or response.get('organizationId') != connection['organizationId']:
        raise AppError('Reels no confirmó el registro de la conexión.')
    verified = crm_command(crm_root, 'verify', portal.url)
    if verified.get('configured') is not True or verified.get('verified') is not True:
        raise AppError('El CRM no confirmó acceso a su entrada exclusiva de Reels.')
    write_private_json(options_path, {**options, 'organizationId': connection['organizationId'],
                                     'extractors': extractors, 'instagram': instagram})
    print('Activando la entrada de WhatsApp y su productor...', flush=True)
    enable_flag(crm_root / '.env.infinite')
    run_command(COMPOSE + ['up', '-d', '--pull', 'never', 'app'], cwd=crm_root, timeout=180)
    check_crm_health()
    # A separate process/lock/queue; the public portal worker keeps running.
    result = run_command([sys.executable, '-m', 'marketing.crm_worker', 'start'], cwd=config.root)
    try:
        started = json.loads(result)
    except ValueError:
        started = {}
    if not isinstance(started, dict) or started.get('running') is not True:
        raise AppError('El productor CRM no confirmó su inicio.')
    if os.name == 'nt':
        print('Configurando recuperación del productor al iniciar sesión...', flush=True)
        run_command(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                     '-File', str(config.root / 'scripts/install-crm-worker-recovery.ps1')], cwd=config.root)
    return {'state': 'active', 'organizationId': connection['organizationId'],
            'portalUrl': portal.url, 'instagram': instagram['username'],
            'note': 'Conexión activada. La lectura de una referencia real se verifica con el primer pedido.'}


def main():
    parser = argparse.ArgumentParser(description='Conectar los servicios existentes CRM y Reels en el equipo productor.')
    parser.add_argument('--crm-root', required=True)
    parser.add_argument('--tools-root', default='D:/Herramientas/marketing/instagram-reference')
    parser.add_argument('--verified-image-commit', help='Reutilizar solo una imagen ya comprobada con este commit de build exacto.')
    args = parser.parse_args()
    try:
        print(json.dumps(activate(args.crm_root, args.tools_root, verified_image_commit=args.verified_image_commit), ensure_ascii=False))
    except AppError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print('No se completó la activación. Se conservaron las conexiones existentes y no se imprimieron secretos.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
