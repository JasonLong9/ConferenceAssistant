"""Build chunks without inventing alignment or sentence timestamps."""

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Optional


@dataclass(frozen=True)
class MeetingChunk:
    chunk_id: str
    meeting_id: str
    meeting_name: str
    content: str
    source_type: str
    chunk_index: int
    source_version: str
    speaker_id: Optional[str] = None
    start_time: Optional[float] = None
    end_time: Optional[float] = None

    def metadata(self):
        return {k: v for k, v in asdict(self).items()
                if v is not None and k != "content"}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     allow_nan=False).encode("utf-8")).hexdigest()


def build_chunks(meeting_id, meeting_name, segments=(), minutes="", *,
                 max_chars=500, max_pause_seconds=3.0, max_span_seconds=None):
    """Accept existing SpeakerSegment objects or dictionaries with identical fields.

    A long segment stays intact. Overlapping segments are accepted, but nested
    end times are rejected: the last source boundary must cover the whole chunk.
    Empty text is skipped only after validating its time range.
    """
    if not isinstance(meeting_id, str) or not meeting_id.strip():
        raise ValueError("meeting_id must be nonempty")
    if not isinstance(meeting_name, str) or not meeting_name.strip():
        raise ValueError("meeting_name must be nonempty")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
        raise ValueError("max_chars must be a positive integer")
    if not math.isfinite(max_pause_seconds) or max_pause_seconds < 0:
        raise ValueError("max_pause_seconds must be finite and nonnegative")
    if max_span_seconds is not None and (not math.isfinite(max_span_seconds) or max_span_seconds <= 0):
        raise ValueError("max_span_seconds must be finite and positive")
    normalized = []
    for segment in segments:
        def field(name):
            return segment[name] if isinstance(segment, dict) else getattr(segment, name)
        start, end = field("start_time"), field("end_time")
        if (isinstance(start, bool) or isinstance(end, bool)
                or not isinstance(start, (int, float)) or not isinstance(end, (int, float))
                or not math.isfinite(start) or not math.isfinite(end)
                or start < 0 or end < start):
            raise ValueError("invalid segment time range")
        text, speaker = field("text"), field("speaker_id")
        if not isinstance(text, str) or not isinstance(speaker, str) or not speaker.strip():
            raise ValueError("segment text and speaker_id must be strings")
        if text.strip():
            normalized.append(dict(start_time=float(start), end_time=float(end),
                                   speaker_id=speaker, text=text.strip()))
    normalized.sort(key=lambda s: (s["start_time"], s["end_time"], s["speaker_id"], s["text"]))
    if not isinstance(minutes, str):
        raise ValueError("minutes must be text")
    version_parts = ["segment-builder-v1", meeting_name, max_chars, max_pause_seconds, normalized, minutes]
    if max_span_seconds is not None:
        version_parts.append(max_span_seconds)
    version = digest(version_parts)
    chunks, buffer = [], []

    def emit(items, kind):
        index = sum(c.source_type == kind for c in chunks)
        content = "\n".join(s["text"] for s in items) if kind == "transcript" else items
        chunk_id = digest([meeting_id, kind, version, index])
        chunks.append(MeetingChunk(chunk_id, meeting_id, meeting_name, content,
                                   kind, index, version,
                                   items[0]["speaker_id"] if kind == "transcript" else None,
                                   items[0]["start_time"] if kind == "transcript" else None,
                                   items[-1]["end_time"] if kind == "transcript" else None))

    for seg in normalized:
        if buffer and (seg["speaker_id"] != buffer[-1]["speaker_id"]
                       or sum(len(s["text"]) for s in buffer) + len(buffer) + len(seg["text"]) > max_chars
                       or (max_span_seconds is not None and seg["end_time"] - buffer[0]["start_time"] > max_span_seconds)
                       or seg["start_time"] - buffer[-1]["end_time"] > max_pause_seconds
                       or seg["end_time"] < buffer[-1]["end_time"]):
            emit(buffer, "transcript")
            buffer = []
        buffer.append(seg)
    if buffer:
        emit(buffer, "transcript")
    for start in range(0, len(minutes.strip()), max_chars):
        emit(minutes.strip()[start:start + max_chars], "minutes")
    return chunks
