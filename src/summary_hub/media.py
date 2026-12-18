"""ffmpeg / ffprobe helpers."""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

AUDIO_KBPS = 32
MIN_VIDEO_KBPS = 60


class MediaError(RuntimeError):
    pass


def _bin(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise MediaError(f"{name} not found on PATH")
    return path


def _run(args: list[str]) -> subprocess.CompletedProcess:
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise MediaError(f"{Path(args[0]).name} failed: {p.stderr.strip()[-400:]}")
    return p


@dataclass
class Probe:
    duration: float
    has_video: bool
    has_audio: bool
    size: int


def probe(path: Path) -> Probe:
    p = _run([_bin("ffprobe"), "-v", "error", "-print_format", "json",
              "-show_format", "-show_streams", str(path)])
    data = json.loads(p.stdout)
    kinds = {s.get("codec_type") for s in data.get("streams", [])}
    return Probe(duration=float(data.get("format", {}).get("duration") or 0.0),
                 has_video="video" in kinds, has_audio="audio" in kinds,
                 size=path.stat().st_size)


def video_kbps_for(duration: float, max_bytes: int) -> int:
    """Video bitrate that keeps the whole file under max_bytes (with 10% headroom)."""
    if duration <= 0:
        return 0
    total_kbps = (max_bytes * 8 * 0.9) / duration / 1000
    return int(total_kbps - AUDIO_KBPS)


def shrink_for_inline(src: Path, dst: Path, duration: float, max_bytes: int) -> Path | None:
    """Re-encode to a small 360p/2fps file that fits max_bytes. None if it cannot fit."""
    if src.stat().st_size <= max_bytes and src.suffix.lower() == ".mp4":
        return src
    vkbps = video_kbps_for(duration, max_bytes)
    if vkbps < MIN_VIDEO_KBPS:
        return None
    vkbps = min(vkbps, 400)
    _run([_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
          "-vf", "scale=-2:'min(360,ih)',fps=2", "-c:v", "libx264", "-preset", "veryfast",
          "-b:v", f"{vkbps}k", "-maxrate", f"{vkbps}k", "-bufsize", f"{vkbps * 2}k",
          "-c:a", "aac", "-ac", "1", "-b:a", f"{AUDIO_KBPS}k", "-movflags", "+faststart", str(dst)])
    if dst.stat().st_size > max_bytes:
        return None
    return dst


def audio_chunks(src: Path, out_dir: Path, chunk_seconds: int = 600) -> list[Path]:
    """Split audio into mono 16 kHz WAV chunks for speech to text."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = out_dir / "chunk_%03d.wav"
    _run([_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vn",
          "-ac", "1", "-ar", "16000", "-f", "segment", "-segment_time", str(chunk_seconds),
          str(pattern)])
    return sorted(out_dir.glob("chunk_*.wav"))


_PTS = __import__("re").compile(r"pts_time:([0-9.]+)")


def keyframes(src: Path, out_dir: Path, duration: float, *, min_gap: float = 20.0,
              max_frames: int = 60, scene: float = 0.25, width: int = 768) -> list[tuple[float, Path]]:
    """Pick frames where the picture changes (slides, cuts), plus evenly spaced ones if too few.

    Returns [(seconds, jpg path)] sorted by time.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(
        [_bin("ffmpeg"), "-hide_banner", "-nostats", "-i", str(src), "-an", "-sn",
         "-vf", f"fps=2,scale=320:-2,select='gt(scene,{scene})',showinfo", "-vsync", "vfr", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    times = [float(m) for m in _PTS.findall(p.stderr)]
    picked: list[float] = []
    for t in [0.5] + times:            # always keep the first frame (title slide)
        if not picked or t - picked[-1] >= min_gap:
            picked.append(t)
    want = min(max_frames, max(3, int(duration // 120)))   # at least one frame per 2 minutes
    if len(picked) < want and duration > 0:
        step = duration / (want + 1)
        extra = [step * (i + 1) for i in range(want)]
        picked = sorted(set(picked) | {t for t in extra if all(abs(t - q) >= min_gap / 2 for q in picked)})
    if len(picked) > max_frames:        # keep an even spread
        stride = len(picked) / max_frames
        picked = [picked[int(i * stride)] for i in range(max_frames)]
    frames = []
    for i, t in enumerate(picked):
        dst = out_dir / f"frame_{i:03d}.jpg"
        r = subprocess.run([_bin("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.2f}",
                            "-i", str(src), "-frames:v", "1", "-vf", f"scale='min({width},iw)':-2",
                            "-q:v", "5", str(dst)], capture_output=True)
        if r.returncode == 0 and dst.exists():
            frames.append((t, dst))
    return frames


def timestamp(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
