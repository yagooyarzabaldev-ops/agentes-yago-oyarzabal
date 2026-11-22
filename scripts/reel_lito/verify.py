"""Read-only media QA for a picture revision that must preserve existing audio.

The output directory contains evidence only. No input is rewritten, normalized,
uploaded or played; a successful report does not assert perceptual approval.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
import subprocess


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def canonical_hash(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def run(command, log=None):
    result = subprocess.run([str(v) for v in command], capture_output=True)
    if log:
        log.write_bytes(result.stderr)
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-2500:])
    return result.stdout


def one_stream(metadata, kind):
    streams = [s for s in metadata["streams"] if s["codec_type"] == kind]
    if len(streams) != 1:
        raise ValueError(f"Expected exactly one {kind} stream; found {len(streams)}")
    return streams[0]


def pcm_evidence(path, args, log):
    """Hash decoded samples without resampling, gain changes or a WAV header."""
    command = [args.ffmpeg, "-v", "error", "-nostdin", "-xerror", "-err_detect", "explode",
               "-threads", args.threads, "-i", path, "-map", "0:a:0", "-vn",
               "-c:a", "pcm_s32le", "-threads", args.threads, "-f", "s32le", "-"]
    checksum, size = hashlib.sha256(), 0
    with log.open("wb") as stderr:
        process = subprocess.Popen([str(v) for v in command], stdout=subprocess.PIPE, stderr=stderr)
        try:
            while chunk := process.stdout.read(1024 * 1024):
                checksum.update(chunk)
                size += len(chunk)
            process.stdout.close()
            returncode = process.wait()
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)
    if returncode:
        raise RuntimeError(log.read_text(encoding="utf-8", errors="replace")[-2500:])
    return {"format": "signed 32-bit little-endian PCM; native rate and channels",
            "sha256": checksum.hexdigest(), "bytes": size}


def inspect(path, label, args, out, visual_scan=False):
    before = digest(path)
    metadata = json.loads(run([args.ffprobe, "-v", "error", "-show_streams", "-show_format",
                               "-show_data_hash", "sha256", "-of", "json", path]))
    write_json(out / f"{label}-metadata.json", metadata)
    audio, video = one_stream(metadata, "audio"), one_stream(metadata, "video")
    packet_doc = json.loads(run([args.ffprobe, "-v", "error", "-select_streams", "a:0",
                                 "-show_packets", "-show_data_hash", "sha256", "-show_entries",
                                 "packet=pts,dts,duration,size,flags,data_hash,side_data_list",
                                 "-of", "json", path]))
    write_json(out / f"{label}-audio-packets.json", packet_doc)
    packets = packet_doc["packets"]
    if not packets:
        raise ValueError("Audio has no packets")
    # Ignore file offsets, stream indices and container-specific time bases.
    # Preserve exact rational clocks, payload identity and padding/skip metadata.
    base = Fraction(audio["time_base"])
    normalized = []
    for packet in packets:
        record = {k: packet[k] for k in ("size", "flags", "data_hash", "side_data_list") if k in packet}
        for key in ("pts", "dts", "duration"):
            record[key] = str(int(packet[key]) * base) if key in packet else None
        normalized.append(record)
    payload_hash = run([args.ffmpeg, "-v", "error", "-nostdin", "-i", path,
                        "-map", "0:a:0", "-c:a", "copy", "-f", "hash", "-hash", "sha256", "-"]).decode().strip()
    pcm = pcm_evidence(path, args, out / f"{label}-pcm-decode.log")
    frame_bytes = 4 * int(audio["channels"])
    if pcm["bytes"] % frame_bytes:
        raise ValueError("Decoded audio does not contain an integer number of sample frames")
    pcm["sample_frames"] = pcm["bytes"] // frame_bytes
    pcm["duration_seconds"] = pcm["sample_frames"] / int(audio["sample_rate"])
    decode = [args.ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-v", "info" if visual_scan else "error",
              "-xerror", "-err_detect", "explode", "-threads", args.threads, "-i", path,
              "-map", "0:v:0", "-map", "0:a:0", "-threads", args.threads,
              "-filter_threads", args.threads]
    if visual_scan:
        decode += ["-vf", "blackdetect=d=0.25:pic_th=0.97,freezedetect=n=0.002:d=1.5"]
    decode_log = out / f"{label}-full-decode.log"
    run([*decode, "-f", "null", "-"], decode_log)
    loudness_log = out / f"{label}-loudness.log"
    run([args.ffmpeg, "-hide_banner", "-nostats", "-nostdin", "-threads", args.threads,
         "-i", path, "-map", "0:a:0", "-vn", "-filter_threads", args.threads,
         "-af", "ebur128=peak=true", "-f", "null", "-"], loudness_log)
    loudness_text = loudness_log.read_text(encoding="utf-8", errors="replace")
    integrated = re.findall(r"I:\s+(-?[\d.]+) LUFS", loudness_text)
    peaks = re.findall(r"Peak:\s+(-?[\d.]+) dBFS", loudness_text)
    scan_log = decode_log.read_text(encoding="utf-8", errors="replace")
    result = {
        "file": str(path), "file_sha256": before, "file_bytes": path.stat().st_size,
        "unchanged_during_check": digest(path) == before,
        "video": video, "audio": audio,
        "container_duration_seconds": float(metadata["format"]["duration"]),
        "audio_payload_sha256": payload_hash,
        "audio_packets": {"count": len(packets), "exact_timeline_sha256": canonical_hash(normalized),
                          "first": normalized[0], "last": normalized[-1]},
        "decoded_pcm": pcm, "full_decode": "passed",
        "audio_measurements_only": {"integrated_lufs": float(integrated[-1]) if integrated else None,
                                    "true_peak_dbtp": float(peaks[-1]) if peaks else None,
                                    "gain_or_processing_applied": False},
        "visual_scan": {"performed": visual_scan,
                        "black_intervals": re.findall(r"black_start:([\d.]+) black_end:([\d.]+)", scan_log),
                        "freeze_start_seconds": re.findall(r"freeze_start: ([\d.]+)", scan_log)},
    }
    if not result["unchanged_during_check"]:
        raise ValueError("Input changed while it was being verified")
    return result


def compare(source, final, args):
    audio_fields = ("codec_name", "profile", "sample_rate", "channels", "channel_layout", "extradata_hash")
    checks = []

    def check(name, ok, detail):
        checks.append({"check": name, "passed": bool(ok), "detail": detail})

    check("audio_payload_identical", source["audio_payload_sha256"] == final["audio_payload_sha256"],
          "SHA-256 of all copied audio packet payloads")
    check("audio_packets_and_timing_identical", source["audio_packets"] == final["audio_packets"],
          "Packet count, payload hashes, rational PTS/DTS/duration, flags and skip/padding data")
    check("decoded_audio_identical", source["decoded_pcm"] == final["decoded_pcm"],
          "PCM SHA-256, sample count and duration at native rate/channel layout")
    check("audio_codec_configuration_identical",
          all(source["audio"].get(k) == final["audio"].get(k) for k in audio_fields), list(audio_fields))
    for field in ("start_time", "duration"):
        check(f"audio_{field}_preserved", Fraction(source["audio"][field]) == Fraction(final["audio"][field]),
              {"source": source["audio"][field], "final": final["audio"][field]})
    video = final["video"]
    check("output_format", (video["width"], video["height"], video["codec_name"], video["pix_fmt"])
          == (args.width, args.height, "h264", "yuv420p"), "Expected dimensions, H.264 and yuv420p")
    check("output_fps", Fraction(video["avg_frame_rate"]) == Fraction(str(args.fps)), video["avg_frame_rate"])
    delta = float(video["duration"]) - float(source["video"]["duration"])
    check("picture_duration_preserved", abs(delta) <= 1 / args.fps + 0.000001,
          {"delta_seconds": delta, "tolerance_seconds": 1 / args.fps})
    check("picture_start_preserved", Fraction(video["start_time"]) == Fraction(source["video"]["start_time"]),
          {"source": source["video"]["start_time"], "final": video["start_time"]})
    check("audio_video_extent", abs(float(video["duration"]) - float(final["audio"]["duration"])) <= 1 / args.fps + .000001,
          "Picture and preserved audio must finish within one output frame")
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--final", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="New or empty evidence directory")
    parser.add_argument("--threads", type=int, choices=range(1, 5), default=2)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=1920)
    parser.add_argument("--fps", type=float, default=30)
    parser.add_argument("--visual-scan", action="store_true", help="Flag blacks/freezes in final; requires visual judgement")
    args = parser.parse_args()
    if args.fps <= 0 or min(args.width, args.height) <= 0:
        parser.error("Positive dimensions and fps required")
    args.source = args.source.resolve(strict=True)
    if args.final:
        args.final = args.final.resolve(strict=True)
    out = args.output.resolve()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        parser.error("Output directory must be new or empty; earlier evidence is preserved")
    out.mkdir(parents=True, exist_ok=True)
    report = {"schema_version": 1, "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "mode": "source_final_comparison" if args.final else "source_baseline",
              "perceptual_listening_performed": False, "full_visual_review_performed": False,
              "distinct_image_review": "pending; requires source manifest and exported-frame inspection",
              "tools": {"ffmpeg": run([args.ffmpeg, "-version"]).decode().splitlines()[0],
                        "ffprobe": run([args.ffprobe, "-version"]).decode().splitlines()[0]},
              "threads": args.threads, "technical_pass": False}
    try:
        report["source"] = inspect(args.source, "source", args, out)
        if args.final:
            report["final"] = inspect(args.final, "final", args, out, args.visual_scan)
            report["checks"] = compare(report["source"], report["final"], args)
            report["technical_pass"] = all(c["passed"] for c in report["checks"])
            report["visual_scan_requires_review"] = bool(report["final"]["visual_scan"]["black_intervals"] or
                                                        report["final"]["visual_scan"]["freeze_start_seconds"])
        else:
            report["technical_pass"] = True
        report["editorial_approval"] = "not_assessed"
    except (ValueError, RuntimeError, OSError, KeyError) as exc:
        report["error"] = str(exc)
    write_json(out / "report.json", report)
    print(json.dumps({"report": str(out / "report.json"), "technical_pass": report["technical_pass"],
                      "mode": report["mode"], "error": report.get("error")}, ensure_ascii=False))
    return 0 if report["technical_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
