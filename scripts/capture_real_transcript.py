"""Run in the ORIGINAL audio environment. No synthetic text or speaker fallback."""
import argparse
import contextlib
import hashlib
import io
import json
import platform
import sys
import time
import wave
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audio", default="test_file/河北人设仲裁需求会-1.mp3")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--output", default="output/rag_real")
    args = parser.parse_args()
    root = Path(args.output)
    root.mkdir(parents=True, exist_ok=True)
    started = time.time()
    # Legacy core prints the API key at import. Suppress its import stdout;
    # never preserve that unsafe line in a report or log.
    with contextlib.redirect_stdout(io.StringIO()):
        import core
    from faster_whisper import WhisperModel
    from precision_speaker_id import PrecisionSpeakerIdentifier
    import av
    import torch

    audio_path = Path(args.audio)
    clip = root / "meeting_excerpt.wav"
    # Decode the real recording with existing PyAV; no external ffmpeg needed.
    with av.open(str(audio_path)) as container, wave.open(str(clip), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        remaining = args.seconds * 16000
        for frame in container.decode(audio=0):
            for converted in resampler.resample(frame):
                data = converted.to_ndarray().tobytes()[:remaining * 2]
                out.writeframes(data)
                remaining -= len(data) // 2
            if remaining <= 0:
                break
    duration = core.get_audio_duration(str(clip))
    assert 0 < duration <= args.seconds + .1
    # Configure the existing singleton explicitly: legacy explicit CPU path uses
    # float16, unsupported on CPU. No changes to core or global dependencies.
    device = args.device
    model = WhisperModel("whisper-large-v3", device=device, compute_type="int8")
    captured = []

    class RecordingModel:
        def transcribe(self, *a, **kw):
            rows, info = model.transcribe(*a, **kw)
            rows = list(rows)
            captured[:] = [dict(start=r.start, end=r.end, text=r.text.strip(),
                                avg_logprob=r.avg_logprob, no_speech_prob=r.no_speech_prob)
                           for r in rows]
            return iter(rows), info

    core.WhisperModelSingleton._instance = RecordingModel()
    processor = core.MeetingProcessor(device=device)
    transcript = processor.whisper.transcribe_with_timestamps(str(clip), language="zh")
    assert transcript and all(set(r) == {"start", "end", "text"} for r in transcript)
    assert transcript == [{k: r[k] for k in ("start", "end", "text")} for r in captured]
    identifier = PrecisionSpeakerIdentifier()
    log = io.StringIO()
    with contextlib.redirect_stdout(log):
        speakers = identifier.identify_speakers(str(clip), target_speakers=2)
    log_text = log.getvalue()
    (root / "speaker_run.log").write_text(log_text, encoding="utf-8")
    if any(word in log_text for word in ("应急", "虚拟", "伪造", "聚类失败", "识别失败")):
        raise RuntimeError("legacy speaker fallback detected; inspect speaker_run.log")
    assert speakers, "no actual speaker segments"
    aligned = processor._format_precision_segments(transcript, speakers)
    segments = []
    unmatched = []
    for i, (s, asr) in enumerate(zip(aligned, captured)):
        overlaps = [(max(0, min(s.end_time, p.end_time) - max(s.start_time, p.start_time)), p) for p in speakers]
        overlap, matched = max(overlaps, key=lambda pair: pair[0])
        if overlap:
            assert s.speaker_id == matched.speaker_id
        else:
            unmatched.append(f"asr-{i:04}")
        assert s.text == asr["text"] and (s.start_time, s.end_time) == (asr["start"], asr["end"])
        assert 0 <= s.start_time <= s.end_time <= duration + .1
        if s.text.strip():
            segments.append(dict(segment_id=f"asr-{i:04}", speaker_id=s.speaker_id if overlap else "Unknown",
                                 start_time=s.start_time, end_time=s.end_time, text=s.text,
                                 confidence=None, asr_avg_logprob=asr["avg_logprob"],
                                 asr_no_speech_prob=asr["no_speech_prob"],
                                 speaker_overlap_seconds=overlap,
                                 speaker_assignment="maximum real overlap" if overlap else "unmatched; legacy default rejected"))
    assert segments
    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    report = dict(audio_path=str(audio_path), audio_sha256=sha(audio_path),
                  clip_path=str(clip), clip_sha256=sha(clip), clip_start_seconds=0,
                  clip_duration_seconds=duration, segments=segments,
                  raw_asr=captured,
                  unmatched_segment_ids=unmatched,
                  diarization=[vars(s) for s in speakers],
                  legacy_smoke=dict(python=sys.executable, version=platform.python_version(),
                      imports="passed", entrypoints=["LocalWhisper.transcribe_with_timestamps",
                          "PrecisionSpeakerIdentifier.identify_speakers", "MeetingProcessor._format_precision_segments"],
                      elapsed_seconds=time.time()-started, device=device,
                      environment_adaptations=["project-local setuptools==80.9.0 and pandas==2.2.3 via sys.path",
                          "preloaded CPU int8 singleton", "PyAV WAV excerpt decoding", "legacy import stdout suppressed"],
                      original_environment_direct_import="failed: missing pkg_resources, then pandas/NumPy ABI incompatibility",
                      schema_and_alignment="passed", synthetic_fallback="not detected",
                      speaker_limitation="unmatched ASR segments labeled Unknown instead of legacy default Speaker_0",
                      confidence_note="legacy speaker and timestamp wrapper provide no confidence; raw ASR avg_logprob/no_speech_prob retained, not a calibrated confidence",
                      excluded=["full recording", "cleaning/minutes API", "HTTP/upload", "speaker accuracy against human labels"]))
    (root / "raw_transcript.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(dict(segments=len(segments), seconds=duration, output=str(root), smoke="passed")))


if __name__ == "__main__":
    main()
