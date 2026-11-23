"""Render a labelled, music-only portal reel from ten supplied original images.

No image generation, remote services, synthesized voice or publishing occurs here.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont, ImageOps

WIDTH, HEIGHT, FPS = 1080, 1920, 30
SHOT_FRAMES, TOTAL_FRAMES = 45, 450
SECONDS = TOTAL_FRAMES / FPS
COLORS = ('#d8ec85', '#c99bff', '#ff937e', '#ffb35e', '#d8ec85')
CARDS = (
    ('TU IDEA', 'ACTIVA EL EQUIPO'),
    ('GUION', 'Ordena el mensaje'),
    ('IMAGEN', 'Convierte frases en escenas'),
    ('MONTAJE', 'Une ritmo y música'),
    ('CALIDAD', 'Revisa el reel final'),
)
DEFAULT_DELIVERY = 'entregas/portal-agentes-15s-20261123'


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def command(args, log=None):
    result = subprocess.run([str(part) for part in args], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', check=False)
    if log:
        Path(log).write_text(result.stderr, encoding='utf-8')
    if result.returncode:
        raise RuntimeError(f'{Path(str(args[0])).name} terminó con código {result.returncode}; revisar registro local.')
    return result


@lru_cache(maxsize=64)
def font(size, bold=False):
    names = ('seguisb.ttf', 'segoeui.ttf') if bold else ('segoeui.ttf', 'seguisb.ttf')
    for name in names:
        candidate = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / name
        if candidate.is_file():
            return ImageFont.truetype(str(candidate), size)
    raise RuntimeError('Falta Segoe UI; no sustituir la tipografía sin revisar su tamaño.')


@lru_cache(maxsize=32)
def fitted_font(text, size, max_width, bold=False):
    while size > 22:
        face = font(size, bold)
        if face.getlength(text) <= max_width:
            return face
        size -= 2
    return font(size, bold)


def plan(assets):
    return {
        'format': {'width': WIDTH, 'height': HEIGHT, 'fps': FPS, 'duration_seconds': SECONDS},
        'intent': 'Recreación visual de una idea que recorre guion, imagen, montaje y calidad.',
        'duration_reason': 'El cliente solicitó expresamente un reel visual de 15 segundos.',
        'disclosure': 'RECREACIÓN VISUAL', 'brand': 'INFINITEPROCESS',
        'voice': {'mode': 'none', 'reason': 'El pedido es visual con texto y música; no solicita narración.'},
        'capture': {'mode': 'recreation', 'real_activity_claimed': False},
        'shots': [{'id': f'shot-{i + 1:02d}', 'image_id': f'original-{i + 1:02d}',
                   'path': f'assets/{i + 1:02d}.png', 'start_frame': i * SHOT_FRAMES,
                   'end_frame_exclusive': (i + 1) * SHOT_FRAMES, 'seconds': 1.5,
                   'card': i // 2, 'motion': ['camera_drift', 'progressive_trace', 'scan', 'pulsing_nodes'],
                   'transition': ('cut', 'slit', 'trace', 'diagonal_mask')[i % 4]}
                  for i in range(10)],
        'cards': [{'start': i * 3, 'end': (i + 1) * 3, 'title': title, 'subtitle': subtitle,
                   'words': len((title + ' ' + subtitle).split())} for i, (title, subtitle) in enumerate(CARDS)],
        'music': {'source_start_seconds': 0, 'speed': 1, 'loop': False, 'edl_applied': False,
                  'add_after_picture_lock': True, 'fade_out_seconds': .3,
                  'sidechain': 'not_applicable_no_voice', 'target_lufs': -14, 'true_peak_ceiling_dbtp': -2},
    }


class Composer:
    def __init__(self, images):
        self.images = images
        self.veil = Image.new('RGBA', (WIDTH, HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(self.veil)
        for y in range(HEIGHT):
            top = max(0, 1 - y / 650)
            bottom = max(0, (y - 1370) / 550)
            alpha = int(min(242, max(top * 242, bottom * 240)))
            if alpha:
                draw.line((0, y, WIDTH, y), fill=(5, 7, 12, alpha))
        self.brand_font = font(29, True)
        self.label_font = font(26, True)
        self.small_font = font(24)

    def frame(self, number):
        index = min(number // SHOT_FRAMES, 9)
        local = number % SHOT_FRAMES
        progress = local / (SHOT_FRAMES - 1)
        t = number / FPS
        block = index // 2
        color = COLORS[block]
        rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        # Camera motion is separate from the animated traces, nodes and scan below.
        zoom = 1.025 + .055 * progress
        background = self.images[index]
        crop_w, crop_h = int(WIDTH / zoom), int(HEIGHT / zoom)
        drift = (progress - .5) * (1 if index % 2 else -1)
        left = int((WIDTH - crop_w) / 2 + drift * 16)
        top = int((HEIGHT - crop_h) / 2 + math.sin(progress * math.pi) * 10)
        frame = background.crop((left, top, left + crop_w, top + crop_h)).resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC).convert('RGBA')
        frame.alpha_composite(self.veil)
        motion = Image.new('RGBA', (WIDTH, HEIGHT))
        draw = ImageDraw.Draw(motion)
        scan_y = 540 + int((progress * .84 + (index % 3) * .08) * 820)
        draw.rectangle((76, scan_y, 1004, scan_y + 42), fill=(*rgb, 10))
        draw.line((76, scan_y, 1004, scan_y), fill=(*rgb, 100), width=2)
        route = [(110, 1270), (250, 1270), (340, 1175), (520, 1175), (610, 1090), (835, 1090), (960, 960)]
        if index % 2:
            route = [(WIDTH - x, y + 60) for x, y in route]
        length = progress * (len(route) - 1)
        for segment in range(len(route) - 1):
            fraction = min(1, max(0, length - segment))
            a, b = route[segment], route[segment + 1]
            if fraction:
                endpoint = (a[0] + (b[0] - a[0]) * fraction, a[1] + (b[1] - a[1]) * fraction)
                draw.line((*a, *endpoint), fill=(*rgb, 150), width=3)
            if length >= segment:
                radius = 5 + 3 * (1 + math.sin(t * 8 - segment)) / 2
                draw.ellipse((a[0] - radius * 3, a[1] - radius * 3, a[0] + radius * 3, a[1] + radius * 3), fill=(*rgb, 20))
                draw.ellipse((a[0] - radius, a[1] - radius, a[0] + radius, a[1] + radius), fill=(*rgb, 230))
        # Brief masks keep the centre available throughout most of each 45-frame shot.
        if index and local < 5:
            strength = 1 - local / 5
            if index % 4 == 1:
                x = int(WIDTH * local / 5)
                draw.polygon([(x - 90, 460), (x + 30, 460), (x + 260, 1490), (x + 140, 1490)], fill=(*rgb, int(110 * strength)))
            elif index % 4 == 2:
                draw.line((70, 460 + local * 200, 1010, 460 + local * 200), fill=(*rgb, int(180 * strength)), width=7)
            elif index % 4 == 3:
                x = int(WIDTH * strength)
                draw.polygon([(0, 460), (x, 460), (max(0, x - 400), 1490), (0, 1490)], fill=(5, 7, 12, int(120 * strength)))
        frame.alpha_composite(motion)
        draw = ImageDraw.Draw(frame)
        draw.rounded_rectangle((70, 110, 445, 166), radius=8, fill=(11, 14, 19, 225), outline=(*rgb, 150), width=1)
        draw.text((90, 122), 'RECREACIÓN VISUAL', font=self.label_font, fill='#fff6ed')
        draw.text((72, 225), f'{block + 1:02d} / 05', font=self.small_font, fill=color)
        title, subtitle = CARDS[block]
        title_font = fitted_font(title, 108 if block else 98, 930, True)
        subtitle_font = fitted_font(subtitle, 58 if block else 66, 930, block == 0)
        draw.text((68, 270), title, font=title_font, fill='#fff6ed', stroke_width=1)
        draw.text((72, 400), subtitle, font=subtitle_font, fill='#fff6ed')
        # A real timeline; the ten marks correspond to the ten supplied originals.
        draw.line((82, 1585, 998, 1585), fill=(255, 246, 237, 42), width=2)
        draw.line((82, 1585, 82 + int(916 * number / (TOTAL_FRAMES - 1)), 1585), fill=color, width=3)
        for point in range(10):
            x = 82 + point * 916 / 9
            radius = 7 if point == index else 4
            draw.ellipse((x - radius, 1585 - radius, x + radius, 1585 + radius), fill=color if point <= index else '#46504f')
        draw.text((72, 1690), 'INFINITEPROCESS', font=self.brand_font, fill='#fff6ed')
        return frame.convert('RGB')


def picture_render(composer, output):
    destination = output / 'montage_without_music.mp4'
    args = ['ffmpeg', '-y', '-hide_banner', '-loglevel', 'warning', '-f', 'rawvideo', '-pixel_format', 'rgb24',
            '-video_size', f'{WIDTH}x{HEIGHT}', '-framerate', str(FPS), '-i', '-', '-an', '-frames:v', str(TOTAL_FRAMES),
            '-c:v', 'libx264', '-preset', 'fast', '-crf', '18', '-pix_fmt', 'yuv420p', '-threads', '4',
            '-movflags', '+faststart', str(destination)]
    with (output / 'picture-render.log').open('w', encoding='utf-8') as log:
        process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
        try:
            for number in range(TOTAL_FRAMES):
                process.stdin.write(composer.frame(number).tobytes())
                if number % SHOT_FRAMES == 0:
                    print(f'picture shot {number // SHOT_FRAMES + 1}/10', flush=True)
            process.stdin.close()
            if process.wait():
                raise RuntimeError('Falló el montaje de imagen; revisar picture-render.log.')
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()
    return destination


def loudness_json(text):
    matches = re.findall(r'\{\s*"input_i".*?\}', text, flags=re.S)
    if not matches:
        raise RuntimeError('FFmpeg no devolvió medición de sonoridad.')
    return json.loads(matches[-1])


def add_music(picture, source, output):
    # Picture has already been closed. The source track receives no edit decision list.
    base = f'atrim=start=0:end={SECONDS},asetpts=PTS-STARTPTS,afade=t=out:st=14.7:d=0.3'
    # Leave half a decibel of encoding headroom; final AAC must remain at or below -2 dBTP.
    measurement = command(['ffmpeg', '-hide_banner', '-i', source, '-af', base + ',loudnorm=I=-14:TP=-2.5:LRA=11:print_format=json',
                           '-f', 'null', '-'], output / 'music-measurement.log')
    measured = loudness_json(measurement.stderr)
    normalize = (f'loudnorm=I=-14:TP=-2.5:LRA=11:measured_I={measured["input_i"]}:'
                 f'measured_TP={measured["input_tp"]}:measured_LRA={measured["input_lra"]}:'
                 f'measured_thresh={measured["input_thresh"]}:offset={measured["target_offset"]}:linear=true')
    result = output / 'reel.mp4'
    command(['ffmpeg', '-y', '-hide_banner', '-i', picture, '-i', source, '-map', '0:v:0', '-map', '1:a:0',
             '-af', base + ',' + normalize, '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-ar', '48000',
             '-t', str(SECONDS), '-movflags', '+faststart', result], output / 'final-mux.log')
    return result, measured


def ancillary(output, production_plan, composer):
    lines, script = [], []
    for i, (title, subtitle) in enumerate(CARDS):
        start, end = i * 3, (i + 1) * 3
        lines += [str(i + 1), f'00:00:{start:02d},000 --> 00:00:{end:02d},000', title, subtitle, '']
        script.append(f'{start:02d}–{end:02d}s: {title} / {subtitle}')
    (output / 'captions.srt').write_text('\n'.join(lines), encoding='utf-8')
    (output / 'subtitulos.srt').write_text('\n'.join(lines), encoding='utf-8')
    (output / 'guion.txt').write_text('RECREACIÓN VISUAL · SIN NARRACIÓN\n\n' + '\n'.join(script) + '\n', encoding='utf-8')
    (output / 'copy.txt').write_text('De una idea al reel: guion, imágenes, montaje y calidad.\n\n'
        'Recreación visual con imágenes generadas con IA. No es una captura de actividad real.\n'
        'Música: Yago Oyarzabal - chatgpt, autoría propia declarada y uso autorizado.\n\n'
        '#InfiniteProcess #AgentesIA #Reels\n', encoding='utf-8')
    composer.frame(25).save(output / 'portada.png')
    write_json(output / 'plan.json', production_plan)


def verify(video, picture, output):
    metadata = json.loads(command(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', video]).stdout)
    visual = next(stream for stream in metadata['streams'] if stream['codec_type'] == 'video')
    audio = next(stream for stream in metadata['streams'] if stream['codec_type'] == 'audio')
    assert (visual['width'], visual['height'], visual['codec_name'], audio['codec_name']) == (WIDTH, HEIGHT, 'h264', 'aac')
    assert visual['avg_frame_rate'] == '30/1' and int(visual['nb_frames']) == TOTAL_FRAMES
    assert abs(float(metadata['format']['duration']) - SECONDS) < .05
    command(['ffmpeg', '-v', 'error', '-xerror', '-i', video, '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'], output / 'decode.log')
    hashes = [command(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:v:0', '-c', 'copy', '-f', 'hash', '-hash', 'sha256', '-']).stdout.strip()
              for path in (picture, video)]
    assert hashes[0] == hashes[1], 'La mezcla cambió el stream de imagen.'
    measured = command(['ffmpeg', '-hide_banner', '-i', video, '-af', 'loudnorm=I=-14:TP=-2:LRA=11:print_format=json', '-f', 'null', '-'], output / 'final-loudness.log')
    loudness = loudness_json(measured.stderr)
    checks = command(['ffmpeg', '-hide_banner', '-i', video, '-vf', 'blackdetect=d=0.2:pix_th=0.10,freezedetect=n=0.001:d=0.5',
                      '-af', 'silencedetect=n=-50dB:d=1.2', '-f', 'null', '-'], output / 'detection.log')
    detections = [line.strip() for line in checks.stderr.splitlines() if any(word in line for word in ('black_start:', 'freeze_start:', 'silence_start:'))]
    sheet = Image.new('RGB', (270 * 5, 480 * 2), '#101217')
    for i in range(10):
        frame = output / f'frame-{i + 1:02d}.jpg'
        command(['ffmpeg', '-y', '-v', 'error', '-ss', str((i + .5) * 1.5), '-i', video, '-frames:v', '1', '-vf', 'scale=270:480', frame])
        with Image.open(frame) as image:
            sheet.paste(image, ((i % 5) * 270, (i // 5) * 480))
    sheet.save(output / 'contacto.jpg', quality=93)
    return {'metadata': metadata, 'full_decode': True, 'video_stream_preserved': True,
            'video_stream_sha256': hashes[0], 'loudness': loudness, 'detections': detections}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--assets', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--plan-only', action='store_true')
    args = parser.parse_args()
    project = args.project.resolve()
    assets = (args.assets or project / DEFAULT_DELIVERY / 'assets').resolve()
    output = (args.output or project / DEFAULT_DELIVERY / 'output').resolve()
    delivery_root = output.parent
    output.mkdir(parents=True, exist_ok=True)
    production_plan = plan(assets)
    if args.plan_only:
        write_json(output / 'plan.json', production_plan)
        print(json.dumps({'state': 'awaiting_assets', 'assets': str(assets), 'output': str(output)}))
        return
    if (output / 'reel.mp4').exists():
        raise RuntimeError('Ya existe un reel. Usar otra carpeta de salida para conservar la versión previa.')
    paths = [assets / f'{i + 1:02d}.png' for i in range(10)]
    if not all(path.is_file() for path in paths):
        raise RuntimeError('Faltan imágenes: se requieren 01.png a 10.png antes de renderizar.')
    images = []
    for path in paths:
        with Image.open(path) as image:
            images.append(ImageOps.fit(image.convert('RGB'), (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS))
    image_hashes = [digest(path) for path in paths]
    if len(set(image_hashes)) != 10:
        raise RuntimeError('Los diez originales deben tener archivos distintos; no se cuentan alias.')
    music = project / 'content/material/music/yago-chatgpt.mp3'
    music_manifest = json.loads((project / 'production/music-default.json').read_text(encoding='utf-8-sig'))
    if digest(music) != music_manifest['source_sha256']:
        raise RuntimeError('La música no coincide con la fuente autorizada.')
    music_duration = float(command(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                                    '-of', 'default=noprint_wrappers=1:nokey=1', music]).stdout.strip())
    if music_duration < SECONDS:
        raise RuntimeError('El track original no alcanza la duración elegida; no se permite loop.')
    composer = Composer(images)
    ancillary(output, production_plan, composer)
    picture = picture_render(composer, output)
    video, source_loudness = add_music(picture, music, output)
    technical = verify(video, picture, output)
    provenance = {'images': [{'image_id': f'original-{i + 1:02d}', 'path': path.relative_to(delivery_root).as_posix(), 'sha256': image_hashes[i],
                              'source': 'imagegen; supplied by production coordinator', 'start': i * 1.5, 'end': (i + 1) * 1.5} for i, path in enumerate(paths)],
                  'music': {'path': str(music), 'sha256': digest(music), 'title': music_manifest['title'], 'start': 0, 'end': 15,
                            'tempo_changed': False, 'looped': False, 'voice_sidechain': 'not_applicable_no_voice'},
                  'voice': None, 'captions': 'On-screen editorial text, not a speech transcription',
                  'recreation_label_continuous': True, 'source_image_semantics_review': 'pending'}
    write_json(output / 'procedencia.json', provenance)
    blocking = list(technical['detections'])
    final_lufs, final_peak = float(technical['loudness']['input_i']), float(technical['loudness']['input_tp'])
    if not -15.5 <= final_lufs <= -12.5 or final_peak > -2:
        blocking.append('Loudness or peak outside delivery target; inspect final-loudness.log.')
    brief_path = delivery_root / 'brief.json'
    brief = json.loads(brief_path.read_text(encoding='utf-8-sig')) if brief_path.is_file() else {}
    write_json(output / 'technical-checks.json', technical)
    qa = {'status': 'ready' if not blocking else 'needs_material', 'technical_pass': not blocking,
          'summary': 'Render y mediciones técnicas terminados; revisión perceptual indicada por separado.',
          'input_fingerprint': brief.get('input_fingerprint'),
          'video_sha256': digest(video), 'duration_reason': production_plan['duration_reason'],
          'blocking_issues': blocking, 'images': provenance['images'], 'voice_mode': 'none',
          'clean_voice_path': None, 'ducking_applied': False, 'visual_mode': 'recreation',
          'recreation_label': 'Recreación visual', 'recreation_label_evidence': 'output/frame-01.jpg',
          'music_start_seconds': 0, 'music_looped': False, 'music_source_sha256': digest(music),
          'sidechain': 'not_applicable_no_voice', 'picture_without_music_path': picture.relative_to(delivery_root).as_posix(),
          'checks': [{'name': 'FFprobe, duración y 450 frames', 'evidence': 'output/technical-checks.json'},
                     {'name': 'Decodificación completa exit0 y stream de imagen preservado al agregar música', 'evidence': 'output/technical-checks.json'},
                     {'name': 'Sonoridad y pico del MP4 final', 'evidence': 'output/final-loudness.log'},
                     {'name': 'Contacto extraído de diez tiempos distintos del export', 'evidence': 'output/contacto.jpg'}],
          'source_loudness': source_loudness,
          'perceptual_review': {'visual': 'pending', 'listening': 'pending',
                               'limits': 'Technical render checks do not establish complete viewing or listening.'}}
    write_json(output / 'QA.json', qa)
    write_json(delivery_root / 'result.json', {'status': qa['status'], 'summary': qa['summary']})
    print(json.dumps({'state': qa['status'], 'technical_pass': qa['technical_pass'], 'reel': str(video), 'sha256': qa['video_sha256']}, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(f'Error: {error}', file=sys.stderr)
        raise SystemExit(1)
