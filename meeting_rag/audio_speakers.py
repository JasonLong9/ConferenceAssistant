"""Local Whisper transcription and anonymous speaker clustering."""

import os
import subprocess
from pathlib import Path

from .media import PermanentProcessingError, media_tool


class WhisperTranscriber:
    def __init__(self, model_dir, device):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(str(model_dir), device=device, compute_type="default" if device == "cuda" else "int8")

    def __call__(self, path):
        segments, _ = self.model.transcribe(decode(path), beam_size=1, temperature=0,
                                            vad_filter=True, word_timestamps=True,
                                            condition_on_previous_text=False)
        rows = []
        for segment in segments:
            words = segment.words or []
            group = []
            for word in words:
                if group and word.start - group[-1].end >= 0.7:
                    rows.append(self._span(group))
                    group = []
                group.append(word)
            if group:
                rows.append(self._span(group))
            elif not words:
                rows.append({"start": segment.start, "end": segment.end, "text": segment.text.strip()})
        return rows

    @staticmethod
    def _span(words):
        return {"start": words[0].start, "end": words[-1].end,
                "text": "".join(word.word for word in words).strip()}


def speaker_model_path():
    value = os.getenv("CONFERENCE_SPEAKER_MODEL")
    return Path(value).resolve() if value else None


def decode(path, start=None, end=None):
    import numpy as np

    command = [media_tool("ffmpeg"), "-v", "error"]
    if start is not None:
        command.extend(("-ss", str(start)))
    command.extend(("-i", str(path)))
    if end is not None:
        command.extend(("-t", str(end - start)))
    command.extend(("-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"))
    output = subprocess.run(command, check=True, capture_output=True, timeout=120)
    return np.frombuffer(output.stdout, dtype="<f4").copy()


class SpeakerClusterer:
    """Cluster ASR utterance spans by WeSpeaker embeddings across an entire meeting."""

    def __init__(self, model):
        import sherpa_onnx

        if not model.is_file():
            raise PermanentProcessingError("configured WeSpeaker ONNX file is missing")
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=2)
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)

    def label(self, path, rows):
        import numpy as np

        clusters = []
        labelled = []
        for row in rows:
            start, end = row["start"], row["end"]
            if end - start < 0.8:
                labelled.append(dict(row, speaker_id="Unknown"))
                continue
            stream = self.extractor.create_stream()
            stream.accept_waveform(16000, decode(path, start, end))
            stream.input_finished()
            if not self.extractor.is_ready(stream):
                labelled.append(dict(row, speaker_id="Unknown"))
                continue
            vector = np.asarray(self.extractor.compute(stream), dtype=np.float32)
            norm = np.linalg.norm(vector)
            if not np.isfinite(norm) or norm <= 0:
                labelled.append(dict(row, speaker_id="Unknown"))
                continue
            vector /= norm
            scores = [float(vector @ center / np.linalg.norm(center)) for center in clusters]
            best = max(range(len(scores)), key=scores.__getitem__) if scores else None
            if best is None or scores[best] < 0.55:
                best = len(clusters)
                clusters.append(vector)
            else:
                clusters[best] += vector
            labelled.append(dict(row, speaker_id=f"Speaker_{best + 1}"))
        return labelled
