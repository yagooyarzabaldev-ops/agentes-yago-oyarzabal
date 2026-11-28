"""Render a documentary edit from explicit source intervals, without any audio.

Run after activating the project's audiovisual tools. FFmpeg, FFprobe and Pillow
(only for still-image orientation) must already be installed. Source crops use
display coordinates after rotation. A new output directory preserves earlier
edits. Technical verification never marks the result perceptually approved.

CLI: python render.py --plan ABSOLUTE.json --output-dir ABSOLUTE_NEW_DIRECTORY
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def number(value, label, low=None, high=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} debe ser un número.")
    value = float(value)
    if not math.isfinite(value) or (low is not None and value < low) or (high is not None and value > high):
        raise ValueError(f"{label} fuera de rango.")
    return value


def integer(value, label, low, high):
    result = number(value, label, low, high)
    if not result.is_integer():
        raise ValueError(f"{label} debe ser entero.")
    return int(result)


def absolute_file(value, label):
    if not isinstance(value, str) or not value:
        raise ValueError(f"Falta {label}.")
    path = Path(value)
    if not path.is_absolute() or not path.is_file():
        raise ValueError(f"{label} debe ser la ruta absoluta de un archivo existente.")
    return path.resolve()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def probe(path, ffprobe):
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        check=True, capture_output=True, text=True, encoding="utf-8",
    )
    data = json.loads(result.stdout)
    video = next((item for item in data.get("streams", []) if item.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError(f"No hay imagen de video en {path.name}.")
    rotation = float(video.get("tags", {}).get("rotate", 0))
    for side in video.get("side_data_list", []):
        if "rotation" in side:
            rotation = float(side["rotation"])
    width, height = int(video["width"]), int(video["height"])
    if round(rotation) % 180 == 90:
        width, height = height, width
    return {
        "width": width, "height": height, "rotation": rotation,
        "duration": float(data.get("format", {}).get("duration", video.get("duration", 0))),
        "video_stream": video, "streams": data["streams"],
    }


def run_ffmpeg(args, output, label, ffmpeg):
    log = output / "render.log"
    with log.open("a", encoding="utf-8") as stream:
        stream.write(f"\n--- {label} ---\n")
        stream.flush()
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "warning", "-n", *map(str, args)],
            cwd=output, stdout=stream, stderr=stream,
        )
    if result.returncode:
        tail = log.read_text(encoding="utf-8", errors="replace")[-1800:]
        raise RuntimeError(f"FFmpeg falló en {label}. Revisá {log}\n{tail}")


def normalize_still(path, output, label):
    # EXIF orientation is applied before crop coordinates are interpreted.
    from PIL import Image, ImageOps

    target = output / "normalized" / f"{label}.png"
    with Image.open(path) as image:
        upright = ImageOps.exif_transpose(image).convert("RGB")
        upright.save(target)
        width, height = upright.size
    return target, {"width": width, "height": height, "duration": None, "rotation": "EXIF applied"}


def text_value(value, label, maximum=350):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError(f"{label} debe ser texto de hasta {maximum} caracteres.")
    return value


def ass_text(text):
    # Plan text is content, never ASS override syntax.
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}").replace("\r", "").replace("\n", "\\N")


def ass_time(seconds):
    centiseconds = round(seconds * 100)
    hours, rest = divmod(centiseconds, 360000)
    minutes, rest = divmod(rest, 6000)
    whole, fraction = divmod(rest, 100)
    return f"{hours}:{minutes:02}:{whole:02}.{fraction:02}"


def write_ass(plan, timeline, output, width, height, total):
    sx, sy = width / 1080, height / 1920
    light = plan.get("theme", "dark") == "light"
    title_color = "&H00352E28" if light else "&H00F3F5FF"
    title_outline = "&H00F5F4EE" if light else "&H00201A16"
    subtitle_color = "&H004E5940" if light else "&H0094D2FF"
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Title,Segoe UI Bold,{round(72*sy)},{title_color},&H00FFFFFF,{title_outline},&H70201A16,-1,0,0,0,100,100,0.5,0,1,2,1,7,{round(78*sx)},{round(78*sx)},{round(170*sy)},1
Style: Subtitle,Segoe UI,{round(36*sy)},{subtitle_color},&H00FFFFFF,{title_outline},&H70201A16,-1,0,0,0,100,100,0.6,0,1,1.5,1,7,{round(78*sx)},{round(78*sx)},{round(285*sy)},1
Style: Caption,Segoe UI Bold,{round(56*sy)},&H00FFFFFF,&H00FFFFFF,&H00130F0D,&H70130F0D,-1,0,0,0,100,100,0,0,1,3,1,2,{round(90*sx)},{round(90*sx)},{round(275*sy)},1
Style: CaptionLight,Segoe UI Bold,{round(56*sy)},&H00352E28,&H00FFFFFF,&H00F5F4EE,&H00F5F4EE,-1,0,0,0,100,100,0,0,1,2,0,2,{round(90*sx)},{round(90*sx)},{round(275*sy)},1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    events = []

    def event(start, end, style, text, layer):
        if text:
            events.append(f"Dialogue: {layer},{ass_time(start)},{ass_time(end)},{style},,0,0,0,,{{\\fad(120,80)}}{ass_text(text)}\n")

    for scene in timeline:
        event(scene["start"], scene["end"], "Title", scene["title"], 1)
        event(scene["start"], scene["end"], "Subtitle", scene["subtitle"], 1)
    captions = plan.get("captions", [])
    if not isinstance(captions, list):
        raise ValueError("captions debe ser una lista.")
    previous_end = 0.0
    for index, cue in enumerate(captions):
        if not isinstance(cue, dict):
            raise ValueError("Cada subtítulo debe ser un objeto.")
        start = number(cue.get("start"), f"captions[{index}].start", 0, total)
        end = number(cue.get("end"), f"captions[{index}].end", 0, total + 0.001)
        if end <= start or start < previous_end - 0.001:
            raise ValueError("Subtítulos fuera de orden o superpuestos.")
        text = text_value(cue.get("text"), f"captions[{index}].text")
        # Split at picture cuts so text contrast follows the actual background.
        for scene in timeline:
            a, b = max(start, scene["start"]), min(end, scene["end"])
            if b > a:
                style = "CaptionLight" if light and scene["mode"] == "ambient" else "Caption"
                event(a, b, style, text, 2)
        previous_end = end
    (output / "overlay.ass").write_text(header + "".join(events), encoding="utf-8-sig")


def crop_filter(scene, width, height, duration):
    crop = scene.get("crop")
    if crop is None:
        x, y, cw, ch = 0.0, 0.0, float(width), float(height)
    else:
        if not isinstance(crop, list) or len(crop) != 4:
            raise ValueError("crop debe ser [x,y,width,height] o null.")
        x, y, cw, ch = [number(value, "crop", 0) for value in crop]
    if cw < 2 or ch < 2 or x + cw > width + 0.01 or y + ch > height + 0.01:
        raise ValueError("El crop queda fuera de la imagen orientada.")
    end = scene.get("pan_end", [x, y])
    if not isinstance(end, list) or len(end) != 2:
        raise ValueError("pan_end debe ser [x,y].")
    ex, ey = [number(value, "pan_end", 0) for value in end]
    if ex + cw > width + 0.01 or ey + ch > height + 0.01:
        raise ValueError("El final del paneo queda fuera de la imagen.")
    expression = f"crop={cw:g}:{ch:g}:x='{x:g}+({ex-x:g})*min(t/{duration:.9f},1)':y='{y:g}+({ey-y:g})*min(t/{duration:.9f},1)'"
    return expression, [x, y, cw, ch], [ex, ey]


def zoom_filter(end, frames, width, height, fps):
    return (
        f"zoompan=z='1+{end-1:.9f}*min(on/{max(1,frames-1)},1)':"
        f"x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={width}x{height}:fps={fps}"
    )


def render(plan_path, output, validate_only=False):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ValueError("Activá scripts/activar-herramientas.ps1: faltan FFmpeg/FFprobe en PATH.")
    plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    if not isinstance(plan, dict):
        raise ValueError("El plan debe ser un objeto JSON.")
    if plan.get("theme", "dark") not in ("light", "dark"):
        raise ValueError("theme debe ser light o dark.")
    bg_brightness = number(plan.get("background_brightness", 0 if plan.get("theme") == "light" else -0.10), "background_brightness", -0.3, 0.3)
    bg_saturation = number(plan.get("background_saturation", 0.95), "background_saturation", 0, 2)
    width = integer(plan.get("width", 1080), "width", 240, 2160)
    height = integer(plan.get("height", 1920), "height", 240, 3840)
    fps = integer(plan.get("fps", 30), "fps", 1, 60)
    if width % 2 or height % 2:
        raise ValueError("Ancho y alto deben ser pares para H.264 yuv420p.")
    source_map, scenes = plan.get("sources"), plan.get("scenes")
    if not isinstance(source_map, dict) or not source_map or not isinstance(scenes, list) or not 1 <= len(scenes) <= 200:
        raise ValueError("Se requieren sources y entre1 y200 escenas.")
    sources = {alias: absolute_file(path, f"sources.{alias}") for alias, path in source_map.items()}
    if any(not isinstance(alias, str) or not alias for alias in sources):
        raise ValueError("Los alias de fuentes deben ser cadenas no vacías.")
    needs_background = any(isinstance(scene, dict) and scene.get("mode") == "ambient" for scene in scenes)
    background = absolute_file(plan.get("background"), "background") if needs_background else None
    if background and background.suffix.lower() not in IMAGE_EXTENSIONS:
        raise ValueError("background debe ser una imagen estática.")
    output.mkdir(parents=True, exist_ok=False)
    (output / "parts").mkdir()
    (output / "normalized").mkdir()
    dump(output / "plan.json", plan)
    source_info, prepared = {}, {}
    for index, (alias, path) in enumerate(sources.items()):
        if path.suffix.lower() in IMAGE_EXTENSIONS:
            prepared[alias], info = normalize_still(path, output, f"source-{index:03}")
            info["is_image"] = True
        else:
            prepared[alias], info = path, probe(path, ffprobe)
            info["is_image"] = False
        source_info[alias] = {"path": str(path), "sha256": digest(path), **info}
    if background:
        background_ready, _ = normalize_still(background, output, "background")
    else:
        background_ready = None

    timeline, cumulative_frames = [], 0
    scene_ids = set()
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise ValueError("Cada escena debe ser un objeto.")
        scene_id = text_value(scene.get("id", f"scene-{index+1:03}"), "scene.id", 100)
        if not scene_id or scene_id in scene_ids:
            raise ValueError("Cada escena necesita un id único.")
        scene_ids.add(scene_id)
        alias = scene.get("source")
        if alias not in sources:
            raise ValueError(f"Fuente desconocida en {scene_id}.")
        mode = scene.get("mode", "portrait")
        if mode not in ("portrait", "ambient"):
            raise ValueError("mode debe ser portrait o ambient.")
        duration = number(scene.get("duration"), "duration", 1 / fps, 300)
        frames = max(1, round(duration * fps))
        duration = frames / fps
        speed = number(scene.get("speed", 1), "speed", 0.05, 30)
        start = number(scene.get("source_start", 0), "source_start", 0)
        info = source_info[alias]
        if info["is_image"] and start != 0:
            raise ValueError("source_start debe ser0 para imágenes estáticas.")
        if not info["is_image"] and start + duration * speed > info["duration"] + 1 / fps:
            raise ValueError(f"El tramo {scene_id} excede la duración de su fuente.")
        crop, box, pan_end = crop_filter(scene, info["width"], info["height"], duration)
        zoom_end = number(scene.get("zoom_end", 1), "zoom_end", 1, 1.35)
        row = {
            "id": scene_id, "source": alias, "source_start": start,
            "source_end": start + duration * speed if not info["is_image"] else None,
            "source_sha256": info["sha256"], "frames": frames, "duration": duration,
            "start": cumulative_frames / fps, "end": (cumulative_frames + frames) / fps,
            "speed": speed, "role": text_value(scene.get("role", ""), "role", 100),
            "mode": mode, "crop": box, "pan_end": pan_end, "zoom_end": zoom_end,
            "title": text_value(scene.get("title", ""), "title", 140),
            "subtitle": text_value(scene.get("subtitle", ""), "subtitle", 200),
        }
        timeline.append(row)
        cumulative_frames += frames
    total = cumulative_frames / fps
    if plan.get("maximum_duration_seconds") is not None:
        maximum = number(plan["maximum_duration_seconds"], "maximum_duration_seconds", 0)
        if total > maximum + 1e-6:
            raise ValueError("La suma de escenas supera la duración máxima del pedido.")
    if plan.get("duration_seconds") is not None:
        declared = number(plan["duration_seconds"], "duration_seconds", 0)
        if abs(total - declared) > 1 / fps:
            raise ValueError("La duración declarada no coincide con el reloj de escenas.")
    write_ass(plan, timeline, output, width, height, total)
    if validate_only:
        dump(output / "validated-plan.json", {
            "status": "plan_validated_no_video_rendered", "duration": total,
            "frames": cumulative_frames, "scenes": timeline,
            "limits": "Valida rutas, orientación, crops, duración disponible y reloj. No aprueba selección visual ni lectura.",
        })
        print(json.dumps({"status": "plan_validated_no_video_rendered", "scenes": len(timeline), "duration": total, "frames": cumulative_frames}), flush=True)
        return

    for index, row in enumerate(timeline):
        info, source = source_info[row["source"]], prepared[row["source"]]
        inputs = []
        if row["mode"] == "ambient":
            inputs += ["-loop", "1", "-framerate", fps, "-i", background_ready]
        if info["is_image"]:
            inputs += ["-loop", "1", "-framerate", fps, "-i", source]
        else:
            inputs += ["-ss", row["source_start"], "-threads", "2", "-i", source]
        source_index = 1 if row["mode"] == "ambient" else 0
        crop, _, _ = crop_filter(row, info["width"], info["height"], row["duration"])
        base = f"[{source_index}:v]setpts=(PTS-STARTPTS)/{row['speed']:.9f},fps={fps},{crop},setsar=1"
        if row["mode"] == "portrait":
            graph = (
                base + f",scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                + zoom_filter(row["zoom_end"], row["frames"], width, height, fps)
                + ",format=yuv420p[out]"
            )
        else:
            slot_height = round(height * 1050 / 1920)
            factor = min(width / row["crop"][2], slot_height / row["crop"][3])
            vw = max(2, int(row["crop"][2] * factor) // 2 * 2)
            vh = max(2, int(row["crop"][3] * factor) // 2 * 2)
            vx = (width - vw) // 2
            vy = round(height * 440 / 1920) + (slot_height - vh) // 2
            graph = (
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                + zoom_filter(1.025, row["frames"], width, height, fps)
                + f",eq=brightness={bg_brightness}:saturation={bg_saturation},setsar=1[bg];"
                + base + f",scale={vw}:{vh},"
                + zoom_filter(row["zoom_end"], row["frames"], vw, vh, fps)
                + f",format=yuv420p[shot];[bg][shot]overlay={vx}:{vy}:shortest=1,format=yuv420p[out]"
            )
        part = output / "parts" / f"part-{index+1:04}.mp4"
        run_ffmpeg([
            "-filter_threads", "2", "-filter_complex_threads", "2", *inputs,
            "-filter_complex", graph, "-map", "[out]", "-an", "-frames:v", row["frames"],
            "-c:v", "libx264", "-threads", "4", "-preset", "veryfast", "-crf", "18",
            "-pix_fmt", "yuv420p", "-fps_mode", "cfr", "-movflags", "+faststart", part,
        ], output, row["id"], ffmpeg)
        print(json.dumps({"scene": row["id"], "completed": index+1, "total": len(timeline)}), flush=True)

    concat = output / "parts" / "concat.txt"
    concat.write_text("".join(f"file 'part-{index+1:04}.mp4'\n" for index in range(len(timeline))), encoding="ascii")
    video = output / "montaje-mudo.mp4"
    run_ffmpeg([
        "-filter_threads", "2", "-threads", "2", "-f", "concat", "-safe", "0", "-i", concat,
        "-map", "0:v:0", "-an", "-vf", "ass=overlay.ass", "-frames:v", cumulative_frames,
        "-c:v", "libx264", "-threads", "4", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-fps_mode", "cfr", "-movflags", "+faststart", video,
    ], output, "Subtítulos y export sin audio", ffmpeg)
    result = probe(video, ffprobe)
    stream = result["video_stream"]
    checks = {
        "dimensions": [result["width"], result["height"]] == [width, height],
        "frame_count": int(stream.get("nb_frames", -1)) == cumulative_frames,
        "fps": Fraction(stream["avg_frame_rate"]) == fps,
        "no_audio": not any(item.get("codec_type") == "audio" for item in result["streams"]),
        "duration": abs(result["duration"] - total) <= 1 / fps,
    }
    if not all(checks.values()):
        dump(output / "technical-failure.json", checks)
        raise RuntimeError(f"El export no coincide con el plan: {checks}")
    run_ffmpeg(["-threads", "2", "-i", video, "-map", "0:v:0", "-an", "-f", "null", "-"], output, "Decodificación completa", ffmpeg)
    checks["full_decode"] = True
    manifest = {
        "status": "rendered_pending_review", "video": str(video), "video_sha256": digest(video),
        "plan_sha256": digest(plan_path), "width": width, "height": height, "fps": fps,
        "frames": cumulative_frames, "duration": total,
        "sources": {alias: {key: value for key, value in info.items() if key not in ("video_stream", "streams")} for alias, info in source_info.items()},
        "background": {"path": str(background), "sha256": digest(background)} if background else None,
        "scenes": timeline, "technical_checks": checks,
        "perceptual_review": {"visual": "pending", "listening": "not_applicable_no_audio"},
        "limits": "Fuente/crops y métricas no prueban antes/después, coherencia editorial, lectura o calidad perceptual. La selección de roles viene del plan; el renderizador no la certifica.",
        "audio": "No se incorpora audio de cámara, voz ni música. Mezclar solo después de cerrar este montaje.",
    }
    dump(output / "render-manifest.json", manifest)
    print(json.dumps({"video": str(video), "duration": total, "frames": cumulative_frames, "status": manifest["status"]}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--validate-only", action="store_true", help="Validar fuentes, crops y reloj sin renderizar video.")
    args = parser.parse_args()
    if not args.plan.is_absolute() or not args.output_dir.is_absolute():
        parser.error("--plan y --output-dir deben ser rutas absolutas.")
    if args.output_dir.exists():
        parser.error("--output-dir ya existe. Elegí una carpeta nueva para conservar versiones previas.")
    try:
        render(args.plan.resolve(), args.output_dir.resolve(), args.validate_only)
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
