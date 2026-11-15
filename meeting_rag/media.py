"""Bounded media decoding. No model loading or network access."""
import json
import math
import os
import shutil
import subprocess
from pathlib import Path


class PermanentProcessingError(RuntimeError):
    """Invalid media or missing dependencies should not be retried blindly."""


def media_tool(name):
    configured = os.getenv(name.upper() + "_PATH")
    path = configured or shutil.which(name)
    if not path or not Path(path).is_file():
        raise PermanentProcessingError(f"{name} unavailable; set {name.upper()}_PATH to the executable or add FFmpeg bin to PATH")
    return str(path)


def audio_duration(path):
    run = subprocess.run([media_tool("ffprobe"), "-v", "error", "-select_streams", "a:0",
                          "-show_entries", "stream=index:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True)
    try:
        data = json.loads(run.stdout)
        duration = float(data["format"]["duration"])
        if run.returncode or not data.get("streams") or not math.isfinite(duration) or duration <= 0:
            raise ValueError()
        return duration
    except (ValueError, KeyError, TypeError):
        raise PermanentProcessingError("media has no audio track or readable duration") from None


def decode_check(path):
    # Decode the entire audio, not just a header probe or stream copy.
    run = subprocess.run([media_tool("ffmpeg"), "-v", "error", "-xerror", "-i", str(path),
                          "-map", "0:a:0", "-f", "null", "-"], capture_output=True)
    if run.returncode:
        raise PermanentProcessingError("recorded audio could not be fully decoded")


def make_plan(path, work_dir, seconds, overlap):
    media_tool("ffmpeg")
    duration = audio_duration(path)
    plan = []
    for index in range(math.ceil(duration / seconds)):
        start, end = index * seconds, min(duration, (index + 1) * seconds)
        plan.append({"segment_id": f"{index:06d}", "path": str(work_dir / f"{index:06d}.wav"),
                     "start": start, "end": end, "decode_start": max(0, start - overlap),
                     "decode_end": min(duration, end + overlap)})
    return plan


def extract_segment(source, item):
    target = Path(item["path"])
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp.wav")
    run = subprocess.run([media_tool("ffmpeg"), "-v", "error", "-xerror", "-y", "-ss", str(item["decode_start"]),
                          "-i", str(source), "-t", str(item["decode_end"] - item["decode_start"]),
                          "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(temp)],
                         capture_output=True)
    if run.returncode or not temp.exists() or temp.stat().st_size <= 44:
        temp.unlink(missing_ok=True)
        raise PermanentProcessingError("failed to decode an audio segment")
    temp.replace(target)
    return target
