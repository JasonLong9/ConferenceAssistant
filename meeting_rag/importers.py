"""Explicit input mapping: never infer words from speaker-only timelines."""

import json
from pathlib import Path

from .chunks import build_chunks


def load_meeting(meeting_id, meeting_name, *, segments_path=None, minutes_path=None,
                 max_chars=500, max_pause_seconds=3.0):
    segments = []
    if segments_path:
        data = json.loads(Path(segments_path).read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            data = data.get("speaker_segments", data.get("segments"))
        if not isinstance(data, list):
            raise ValueError("expected SpeakerSegment list or segments/speaker_segments field; speaker-only timelines are not transcripts")
        for row in data:
            if not isinstance(row, dict) or not all(k in row for k in ("speaker_id", "start_time", "end_time", "text")):
                raise ValueError("expected speaker_id/start_time/end_time/text; no automatic ASR alignment")
            segments.append(row)
    minutes = Path(minutes_path).read_text(encoding="utf-8-sig") if minutes_path else ""
    return build_chunks(meeting_id, meeting_name, segments, minutes,
                        max_chars=max_chars, max_pause_seconds=max_pause_seconds)
