"""Render a fixed-audio documentary edit without modifying its source audio.

The compositor contract is Film(plan_path, width), render(seconds), close(), and
edit with duration, fps and total_frames. Private plans and output stay outside
Git. Run through marketing.telemetry; see README.md beside this module.
"""
from __future__ import annotations

import os

for _key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_key] = "1"

import argparse
import atexit
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import json
import math
import multiprocessing
from pathlib import Path
import shutil
import subprocess
import time


HERE = Path(__file__).resolve().parent
FILM = None
STOP_EVENT = None


def sha256(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def emit(**data):
    print(json.dumps(data, ensure_ascii=False), flush=True)


def probe(path):
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)
    ], text=True, encoding="utf-8"))


def video_probe(path, width, height, fps, frames):
    data = probe(path)
    stream = next(item for item in data["streams"] if item["codec_type"] == "video")
    expected = (width, height, f"{fps}/1", frames)
    actual = (stream["width"], stream["height"], stream["avg_frame_rate"], int(stream["nb_frames"]))
    if actual != expected:
        raise RuntimeError(f"Unexpected encoded picture contract: {actual}, expected {expected}: {path}")
    if stream["codec_name"] != "h264":
        raise RuntimeError(f"Expected H.264 picture: {path}")
    return data


def init_worker(plan, width, stop_event):
    global FILM, STOP_EVENT
    import cv2
    from film import Film

    cv2.setNumThreads(1)
    STOP_EVENT = stop_event
    FILM = Film(plan, width=width)
    atexit.register(FILM.close)


def render_part(job):
    import numpy as np

    started = time.monotonic()
    if STOP_EVENT.is_set():
        raise RuntimeError("Render cancelled after another part failed")
    path = Path(job["path"])
    temporary = path.with_name(path.stem + ".partial.mp4")
    frames = job["end"] - job["start"]
    # libass sees absolute timeline PTS; each encoded part then starts at zero.
    filters = f"setpts=PTS+{job['start']}/{job['fps']}/TB,ass=subtitles.ass,setpts=PTS-STARTPTS"
    cmd = [
        "ffmpeg", "-hide_banner", "-v", "warning", "-y", "-filter_threads", "1",
        "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{job['width']}x{job['height']}",
        "-r", str(job["fps"]), "-i", "pipe:0", "-vf", filters, "-an", "-c:v", "libx264",
        "-preset", "veryfast", "-crf", "18", "-threads", "1", "-pix_fmt", "yuv420p",
        "-r", str(job["fps"]), "-fps_mode", "cfr", "-video_track_timescale", "30000",
        "-frames:v", str(frames), str(temporary),
    ]
    with path.with_suffix(".log").open("w", encoding="utf-8") as log:
        encoder = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log, cwd=job["cwd"])
        number = job["start"]
        try:
            for number in range(job["start"], job["end"]):
                if STOP_EVENT.is_set():
                    raise RuntimeError("Render cancelled after another part failed")
                frame = FILM.render(number / job["fps"])
                if frame.shape != (job["height"], job["width"], 3) or frame.dtype != np.uint8:
                    raise RuntimeError(f"Invalid BGR frame at {number}: {frame.shape}, {frame.dtype}")
                encoder.stdin.write(np.ascontiguousarray(frame).tobytes())
                if (number - job["start"]) % 150 == 0:
                    emit(phase="progress", chunk=job["index"], frame=number - job["start"],
                         total=frames, seconds=round(time.monotonic() - started, 1))
            encoder.stdin.close()
            code = encoder.wait()
            if code:
                raise RuntimeError(f"Encoder failed ({code}); inspect {path.with_suffix('.log')}")
        except BaseException as error:
            STOP_EVENT.set()
            emit(phase="part_failed", chunk=job["index"], frame=number,
                 timeline_seconds=number / job["fps"], error=f"{type(error).__name__}: {error}")
            if encoder.poll() is None:
                encoder.terminate()
                encoder.wait()
            raise
    info = video_probe(temporary, job["width"], job["height"], job["fps"], frames)
    temporary.replace(path)
    result = dict(job, sha256=sha256(path), probe=info, seconds=round(time.monotonic() - started, 2))
    write_json(path.with_suffix(".json"), result)
    return result


def cached_part(job):
    path = Path(job["path"])
    receipt = path.with_suffix(".json")
    if not path.is_file() or not receipt.is_file():
        return None
    try:
        data = read_json(receipt)
        keys = ("fingerprint", "start", "end", "width", "height", "fps")
        if any(data.get(key) != job.get(key) for key in keys) or sha256(path) != data["sha256"]:
            return None
        video_probe(path, job["width"], job["height"], job["fps"], job["end"] - job["start"])
        return dict(data, reused=True)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError):
        return None


def safe_source(value, plan_path):
    path = Path(value)
    if not path.is_absolute():
        path = plan_path.parent / path
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def source_signatures(plan):
    """Catch changed local visual files referenced by the plan without copying them."""
    files = set()

    def visit(value):
        if isinstance(value, dict):
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, str):
            candidate = Path(value)
            try:
                if candidate.is_absolute() and candidate.is_file():
                    files.add(candidate.resolve())
            except OSError:
                pass

    visit(plan)
    return {str(path): sha256(path) for path in sorted(files)}


def render_stills(plan, width, times, directory, duration):
    import cv2
    from film import Film

    cv2.setNumThreads(1)
    film = Film(str(plan), width=width)
    directory.mkdir(parents=True, exist_ok=True)
    results = []
    try:
        for value in times:
            if not 0 <= value < duration:
                raise ValueError(f"Still time must be within [0, {duration}): {value}")
            path = directory / f"frame_{value:010.3f}.png"
            # Stills intentionally inspect the compositor before libass burn-in.
            frame = film.render(value)
            if not cv2.imwrite(str(path), frame):
                raise RuntimeError(f"Could not write still: {path}")
            results.append(dict(time=value, path=str(path), sha256=sha256(path), subtitles_burned=False))
    finally:
        film.close()
    write_json(directory / "manifest.json", dict(plan=str(plan), width=width, stills=results))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="New MP4 path; required except for --stills")
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--workers", type=int, choices=(1, 2), default=2)
    parser.add_argument("--preview", action="store_true", help="540px/15fps review copy, with unchanged audio")
    parser.add_argument("--stills", help="Comma-separated timeline seconds; generate stills only")
    args = parser.parse_args()
    plan_path = args.plan.resolve()
    plan = read_json(plan_path)
    duration = float(plan["duration"])
    source_fps = int(plan["fps"])
    source_frames = int(plan["total_frames"])
    if source_fps != 30 or abs(source_frames / source_fps - duration) > 1e-5:
        raise ValueError("Plan must have an exact 30fps timeline with matching duration and total_frames")
    width = 540 if args.preview else args.width
    height = round(width * 16 / 9)
    if width <= 0 or width % 2 or height % 2 or abs(width * 16 / 9 - height) > 1e-6:
        raise ValueError("Width must yield an even integer 9:16 raster (e.g. 540, 720 or 1080)")
    fps = 15 if args.preview else source_fps
    frames = math.ceil(source_frames * fps / source_fps)
    if args.stills:
        results = render_stills(plan_path, width, [float(t) for t in args.stills.split(",")],
                                args.work.resolve() / "stills", duration)
        emit(status="stills_complete", images=results)
        return
    if not args.output:
        parser.error("--output is required for a video render")
    output = args.output.resolve()
    audio = safe_source(plan["audio_source"], plan_path)
    subtitles = safe_source(plan["subtitle_ass"], plan_path)
    if output == audio:
        raise ValueError("Output must not replace the audio source")
    audio_streams = [stream for stream in probe(audio)["streams"] if stream["codec_type"] == "audio"]
    if not audio_streams or audio_streams[0]["codec_name"] != "aac":
        raise ValueError("Source must contain AAC audio suitable for lossless MP4 stream copy")
    audio_duration = float(audio_streams[0].get("duration", duration))
    if abs(audio_duration - duration) > 0.025:
        raise ValueError(f"Fixed audio and timeline durations differ: {audio_duration}, {duration}")
    inputs = {
        "plan": sha256(plan_path), "compositor": sha256(HERE / "film.py"),
        "exporter": sha256(__file__), "subtitles": sha256(subtitles), "audio_source": sha256(audio),
        "visual_sources": source_signatures(plan), "width": width, "height": height,
        "fps": fps, "frames": frames, "preview": args.preview,
    }
    fingerprint = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    run = args.work.resolve() / "renders" / fingerprint[:20]
    run.mkdir(parents=True, exist_ok=True)
    manifest_path = run / "manifest.json"
    if output.exists():
        previous = read_json(manifest_path) if manifest_path.exists() else {}
        if (previous.get("status") == "complete" and previous.get("fingerprint") == fingerprint
                and previous.get("output") == str(output) and previous.get("output_sha256") == sha256(output)):
            emit(status="complete", output=str(output), reused=True, manifest=str(manifest_path))
            return
        raise FileExistsError(f"Preserving existing output; select a new path: {output}")
    shutil.copyfile(subtitles, run / "subtitles.ass")
    jobs = [dict(index=index, start=start, end=min(frames, start + 450),
                 path=str(run / f"part_{index:03}.mp4"), cwd=str(run), width=width,
                 height=height, fps=fps, fingerprint=fingerprint)
            for index, start in enumerate(range(0, frames, 450))]
    results = []
    pending = []
    for job in jobs:
        cached = cached_part(job)
        if cached:
            results.append(cached)
        else:
            pending.append(job)
    manifest = dict(status="rendering", fingerprint=fingerprint, inputs=inputs, plan=str(plan_path),
                    output=str(output), audio_source=str(audio), source_duration=duration,
                    picture_duration=frames / fps, workers=args.workers, jobs=jobs,
                    results=results, preview=args.preview, audio_reencoded=False,
                    audio_trimmed=False, source_audio_mapped="1:a:0", perceptual_review_claimed=False)
    write_json(manifest_path, manifest)
    emit(phase="start", pending=len(pending), resumed=len(results), total=len(jobs), fingerprint=fingerprint)
    started = time.monotonic()
    try:
        if pending:
            context = multiprocessing.get_context("spawn")
            stop_event = context.Event()
            with ProcessPoolExecutor(max_workers=args.workers, mp_context=context,
                                     initializer=init_worker, initargs=(str(plan_path), width, stop_event)) as pool:
                futures = [pool.submit(render_part, job) for job in pending]
                for future in as_completed(futures):
                    try:
                        result = future.result()
                    except BaseException:
                        stop_event.set()
                        for remaining in futures:
                            remaining.cancel()
                        raise
                    results.append(result)
                    manifest["results"] = sorted(results, key=lambda item: item["index"])
                    write_json(manifest_path, manifest)
                    emit(phase="chunk_complete", chunk=result["index"], complete=len(results), total=len(jobs))
        # Relative, generated filenames avoid ffconcat path quoting on Windows.
        listing = run / "parts.ffconcat"
        listing.write_text("ffconcat version 1.0\n" + "".join(
            f"file '{Path(job['path']).name}'\n" for job in jobs), encoding="utf-8")
        output.parent.mkdir(parents=True, exist_ok=True)
        temporary_output = output.with_name(output.stem + ".partial.mp4")
        # Do not add -t, -shortest, filters or any audio codec encoder here.
        command = ["ffmpeg", "-hide_banner", "-v", "warning", "-y", "-threads", "1",
                   "-filter_threads", "1", "-safe", "0", "-f", "concat", "-i", str(listing),
                   "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
                   "-video_track_timescale", "30000", "-movflags", "+faststart", str(temporary_output)]
        with (run / "mux.log").open("w", encoding="utf-8") as log:
            subprocess.run(command, cwd=run, stderr=log, check=True)
        output_probe = video_probe(temporary_output, width, height, fps, frames)
        if output.exists():
            raise FileExistsError(f"Output appeared during rendering; preserving it: {output}")
        temporary_output.rename(output)
        manifest.update(status="complete", output_sha256=sha256(output), probe=output_probe,
                        elapsed_seconds=round(time.monotonic() - started, 2))
    except BaseException as error:
        manifest.update(status="failed", error=f"{type(error).__name__}: {error}")
        raise
    finally:
        write_json(manifest_path, manifest)
    emit(status="complete", output=str(output), manifest=str(manifest_path),
         seconds=manifest["elapsed_seconds"], sha256=manifest["output_sha256"])


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
