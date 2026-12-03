#!/usr/bin/env python3
"""Verify rendered Artfolio Reel MP4 technical compliance via ffprobe/ffmpeg."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any

EXPECTED_CODEC = "h264"
EXPECTED_WIDTH = 1080
EXPECTED_HEIGHT = 1920
EXPECTED_FPS = 30.0
FPS_TOLERANCE = 0.01


def _parse_rate(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw or raw == "0/0":
        return None
    try:
        return float(Fraction(raw))
    except (ValueError, ZeroDivisionError):
        return None


def _run_ffprobe(video_path: Path) -> dict[str, Any]:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,pix_fmt,channels,sample_rate:format=duration,size,bit_rate",
        "-of",
        "json",
        str(video_path),
    ]
    completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RuntimeError(f"ffprobe failed ({completed.returncode}): {completed.stderr.strip()}")
    return json.loads(completed.stdout)


def _run_deep_decode(video_path: Path) -> tuple[bool, str]:
    cmd = ["ffmpeg", "-v", "error", "-xerror", "-i", str(video_path), "-f", "null", "-"]
    completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
    stderr = completed.stderr.strip()
    return completed.returncode == 0 and not stderr, stderr


def verify_reel_mp4(
    video_path: Path,
    *,
    audio_mode: str = "any",
    expected_duration: float | None = None,
    duration_tolerance: float = 0.15,
    deep: bool = False,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add_check(name: str, passed: bool, detail: str) -> None:
        checks.append({"name": name, "passed": passed, "detail": detail})

    if not video_path.is_file() or video_path.stat().st_size == 0:
        add_check("file", False, f"Missing or empty file: {video_path}")
        return {"video": str(video_path), "valid": False, "checks": checks}

    size_mb = round(video_path.stat().st_size / (1024 * 1024), 2)
    add_check("file", True, f"{size_mb} MiB")

    probe = _run_ffprobe(video_path)
    streams = probe.get("streams", [])
    fmt = probe.get("format", {})

    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]

    if not video_streams:
        add_check("video_stream", False, "No video stream found")
        return {"video": str(video_path), "valid": False, "checks": checks}

    v = video_streams[0]
    codec = v.get("codec_name")
    width = v.get("width")
    height = v.get("height")
    pix_fmt = v.get("pix_fmt")
    fps = _parse_rate(v.get("avg_frame_rate")) or _parse_rate(v.get("r_frame_rate"))
    duration = None
    if fmt.get("duration") is not None:
        try:
            duration = float(fmt["duration"])
        except (TypeError, ValueError):
            duration = None

    add_check("codec", codec == EXPECTED_CODEC, f"{codec} (expected {EXPECTED_CODEC})")
    add_check(
        "dimensions",
        width == EXPECTED_WIDTH and height == EXPECTED_HEIGHT,
        f"{width}x{height} (expected {EXPECTED_WIDTH}x{EXPECTED_HEIGHT})",
    )
    add_check(
        "fps",
        fps is not None and abs(fps - EXPECTED_FPS) <= FPS_TOLERANCE,
        f"{fps:.3f}" if fps is not None else "unknown",
    )

    if duration is None or duration <= 0:
        add_check("duration", False, f"invalid duration: {fmt.get('duration')}")
    elif expected_duration is not None:
        delta = abs(duration - expected_duration)
        add_check(
            "duration",
            delta <= duration_tolerance,
            f"{duration:.3f}s (expected {expected_duration:.3f}s ±{duration_tolerance:.2f}s)",
        )
    else:
        add_check("duration", True, f"{duration:.3f}s")

    audio_desc = (
        ", ".join(
            f"{a.get('codec_name')}/{a.get('channels')}ch/{a.get('sample_rate')}Hz"
            for a in audio_streams
        )
        or "none"
    )
    if audio_mode == "none":
        audio_ok = len(audio_streams) == 0
        hint = " — re-render with --muted or strip silent AAC" if not audio_ok else ""
        add_check("audio", audio_ok, f"{audio_desc} (expected none{hint})")
    elif audio_mode == "required":
        add_check("audio", len(audio_streams) > 0, f"{audio_desc} (expected >=1 stream)")
    else:
        add_check("audio", True, audio_desc)

    if deep:
        decode_ok, decode_err = _run_deep_decode(video_path)
        add_check("deep_decode", decode_ok, "clean" if decode_ok else decode_err)

    valid = all(c["passed"] for c in checks)
    return {
        "video": str(video_path),
        "valid": valid,
        "summary": {
            "codec": codec,
            "width": width,
            "height": height,
            "fps": round(fps, 3) if fps is not None else None,
            "pix_fmt": pix_fmt,
            "duration_seconds": round(duration, 3) if duration is not None else None,
            "size_mb": size_mb,
            "audio_streams": len(audio_streams),
            "audio_mode": audio_mode,
        },
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Artfolio Reel MP4 compliance.")
    parser.add_argument("video", type=Path, help="Path to MP4 file")
    parser.add_argument("--audio-mode", choices=("any", "none", "required"), default="any")
    parser.add_argument("--expected-duration", type=float, default=None)
    parser.add_argument("--duration-tolerance", type=float, default=0.15)
    parser.add_argument("--deep", action="store_true", help="Run full ffmpeg decode verification")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    args = parser.parse_args()

    try:
        report = verify_reel_mp4(
            args.video.expanduser().resolve(),
            audio_mode=args.audio_mode,
            expected_duration=args.expected_duration,
            duration_tolerance=args.duration_tolerance,
            deep=args.deep,
        )
    except Exception as error:
        if args.json:
            print(json.dumps({"video": str(args.video), "valid": False, "error": str(error)}, indent=2))
        else:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        status = "PASS" if report["valid"] else "FAIL"
        print(f"{status}: {report['video']}")
        for check in report["checks"]:
            tag = "PASS" if check["passed"] else "FAIL"
            print(f"  [{tag}] {check['name']}: {check['detail']}")
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
