"""Local Whisper transcription and anonymous speaker clustering."""

import logging
import math
import os
import re
import subprocess
from difflib import SequenceMatcher
from pathlib import Path

from .media import PermanentProcessingError, media_tool

ASR_VERSION = "whisper-beam3-batched-v7"
GAP_RECOVERY_VERSION = "sensevoice-voiced-gaps-v2"
OVERLAP_RECOVERY_VERSION = "pyannote-confirmation-dual-v1"
SAMPLE_RATE = 16000


def suspicious_text(text):
    text = re.sub(r"\s+", "", text)
    if re.search(r"(.{4,24})\1{2,}|(.)\2{11,}", text):
        return True
    if re.search(r"请不吝点赞|請不吝點讚|订阅转发打赏|訂閱轉發打賞|明[镜鏡][与與]点点|中文字幕志[愿願]者", text):
        return True
    return False


def suspicious_transcript(segments):
    """Detect repeated phrases and known Whisper silence hallucinations."""
    if suspicious_text("".join(segment.text for segment in segments)):
        return True
    poor = sum(segment.end - segment.start for segment in segments
               if segment.avg_logprob < -1.2 or segment.compression_ratio > 2.4)
    total = sum(segment.end - segment.start for segment in segments)
    return total > 0 and poor > 0.18 * total


def normalized_speech(text):
    return re.sub(r"[^\w]", "", text.casefold())


def asr_options():
    """Optional recording-language and domain hints, with bounded GPU batching."""
    language = os.getenv("CONFERENCE_ASR_LANGUAGE", "").strip() or None
    hotwords = os.getenv("CONFERENCE_ASR_HOTWORDS", "").strip()
    if len(hotwords) > 600:
        raise PermanentProcessingError("ASR hotwords must be at most 600 characters")
    try:
        batch_size = int(os.getenv("CONFERENCE_ASR_BATCH_SIZE", "4"))
    except ValueError as exc:
        raise PermanentProcessingError("invalid ASR batch size") from exc
    if not 1 <= batch_size <= 16:
        raise PermanentProcessingError("ASR batch size must be between 1 and 16")
    return language, hotwords, batch_size


def audio_config_version():
    """Distinguish a new audio upload when its decoder configuration changes."""
    from .chunks import digest
    language, hotwords, batch_size = asr_options()
    return "asr:" + digest([ASR_VERSION, language, hotwords, batch_size])


def normalize_upload_hotwords(value):
    """Bound optional, upload-specific vocabulary without changing process settings."""
    if not isinstance(value, str) or len(value) > 300:
        raise ValueError("专名词表最多300个字符")
    words = list(dict.fromkeys(word.strip() for word in re.split(r"[，、,；;\r\n]+", value) if word.strip()))
    if len(words) > 30 or any(len(word) > 40 or not re.fullmatch(r"[\w\-·・.()（） /]+", word) for word in words):
        raise ValueError("专名词表最多30个词，每个词最多40个字符")
    return "、".join(words)


def merge_glossary_rows(original, hinted, hotwords):
    """Only adopt locally aligned name edits from a vocabulary-assisted decode."""
    from .asr_review import _canonical_character, PROTECTED

    def normalized_char(char):
        value = _canonical_character(char).casefold()
        return value if len(value) == 1 else char

    def align(rows):
        chars, positions = [], []
        for index, row in enumerate(rows):
            for offset, char in enumerate(row["text"]):
                if char.isalnum():
                    chars.append(normalized_char(char))
                    positions.append((index, offset, char))
        return "".join(chars), positions

    first, original_positions = align(original)
    second, hinted_positions = align(hinted)
    glossary = ["".join(normalized_char(c) for c in term if c.isalnum())
                for term in hotwords.split("、")]
    gained = {term for term in glossary if term and term not in first and term in second}
    if not gained or not first or not second:
        return original
    matcher = SequenceMatcher(None, first, second, autojunk=False)
    if matcher.ratio() < 0.85:
        return original
    spans = [(match.start(), match.end()) for term in gained for match in re.finditer(re.escape(term), second)]
    operations = matcher.get_opcodes()
    edits = {}
    for index, (tag, a, b, c, d) in enumerate(operations):
        if tag == "equal" or max(b - a, d - c) > 6 or not any(start <= c <= d <= end for start, end in spans):
            continue
        if PROTECTED.search(first[a:b] + second[c:d]) or re.search(r"[0-9零〇一二三四五六七八九十百千万亿两兩]", first[a:b] + second[c:d]):
            continue
        before = operations[index - 1] if index else None
        after = operations[index + 1] if index + 1 < len(operations) else None
        anchors = [op[2] - op[1] if op and op[0] == "equal" else 0 for op in (before, after)]
        if sum(anchors) < 4 or not (min(anchors) >= 1 or max(anchors) >= 6):
            continue
        if a == b:
            if a == len(original_positions):
                row, offset, _ = original_positions[-1]
                left = right = offset + 1
            else:
                row, left, _ = original_positions[a]
                right = left
        else:
            row, left, _ = original_positions[a]
            last_row, last, _ = original_positions[b - 1]
            if row != last_row:
                continue
            right = last + 1
        replacement = "".join(position[2] for position in hinted_positions[c:d])
        edits.setdefault(row, []).append((left, right, replacement))
    result = list(original)
    for index, changes in edits.items():
        text = original[index]["text"]
        for start, end, replacement in sorted(changes, reverse=True):
            text = text[:start] + replacement + text[end:]
        result[index] = dict(original[index], text=text, asr_original_text=original[index]["text"])
    revised, _ = align(result)
    if not any(term in revised for term in gained) or any(term in first and term not in revised for term in glossary if term):
        return original
    return result


def recheck_uncertain_rows(samples, rows, recognize, verify):
    """Repair sparse or low-confidence spans only when independent decoders agree."""
    result = []
    for row in rows:
        original = normalized_speech(row["text"])
        duration = row["end"] - row["start"]
        sparse = duration >= 4 and len(original) / duration < 0.8
        if not 1 <= duration <= 20 or not (sparse or row.get("_confidence", 1) < 0.45):
            result.append(row)
            continue
        start = max(0, math.floor(row["start"] * SAMPLE_RATE))
        end = min(len(samples), math.ceil(row["end"] * SAMPLE_RATE))
        try:
            independent = recognize(samples[start:end]).strip()
            candidate = normalized_speech(independent)
            if not candidate or candidate == original or suspicious_text(independent):
                result.append(row)
                continue
            alternate = verify(samples[start:end], independent).strip()
            alternative = normalized_speech(alternate)
        except Exception as exc:
            logging.getLogger(__name__).warning("Uncertain speech recheck unavailable (%s)", type(exc).__name__)
            result.append(row)
            continue
        # A near-empty long span may have lost an entire sentence. Require two richer
        # readings of that same audio; ordinary word corrections require exact agreement.
        same = candidate == alternative
        richer = (sparse and min(len(candidate), len(alternative)) >= max(4, len(original) + 3)
                  and SequenceMatcher(None, candidate, alternative, autojunk=False).ratio() >= 0.75)
        ordinary = not sparse and same and len(alternative) >= 0.75 * len(original)
        if (ordinary or richer) and alternative and alternative != original and not suspicious_text(alternate):
            result.append(dict(row, text=alternate, asr_original_text=row["text"]))
        else:
            result.append(row)
    return result


def recover_short_gaps(path, rows, recognize, verify, *, duration=None):
    """Recover missed brief responses only after VAD and agreement between two decoders."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    options = VadOptions(min_speech_duration_ms=200, min_silence_duration_ms=200, speech_pad_ms=100)
    covered_until = 0.0
    gaps = []
    for row in sorted(rows, key=lambda item: item["start"]):
        if not row["text"].strip():
            continue
        gap = row["start"] - covered_until
        if 1.5 <= gap < 8:
            gaps.append((covered_until, row["start"]))
        covered_until = max(covered_until, row["end"])
    if duration is not None and 1.5 <= duration - covered_until < 8:
        gaps.append((covered_until, duration))

    additions = []
    reader = AudioWindowReader(path)
    for gap_start, gap_end in gaps:
        try:
            samples = reader.read(gap_start, gap_end)
            spans = get_speech_timestamps(samples, options)
        except Exception as exc:
            logging.getLogger(__name__).warning("Short speech window unavailable (%s)", type(exc).__name__)
            continue
        for span in spans:
            left, right = span["start"], span["end"]
            if right - left < 0.4 * SAMPLE_RATE:
                continue
            try:
                text = recognize(samples[left:right]).strip()
                normalized = normalized_speech(text)
                if (not normalized or (len(normalized) < 2 and normalized not in "好行对對是嗯")
                        or suspicious_text(text)):
                    continue
                alternative = verify(samples[left:right], text).strip()
            except Exception as exc:
                logging.getLogger(__name__).warning("Short speech recheck unavailable (%s)", type(exc).__name__)
                continue
            if normalized != normalized_speech(alternative):
                continue
            additions.append({"start": gap_start + left / SAMPLE_RATE,
                              "end": min(gap_end, gap_start + right / SAMPLE_RATE),
                              "text": text, "recovered_from_gap": True, "short_gap_recovery": True,
                              "speaker_id": "Unknown"})
    return sorted([*rows, *additions], key=lambda row: (row["start"], row["end"]))


def gap_recovery_paths():
    model = os.getenv("CONFERENCE_ASR_GAP_MODEL", "").strip()
    tokens = os.getenv("CONFERENCE_ASR_GAP_TOKENS", "").strip()
    if not model and not tokens:
        return None
    if not model or not tokens:
        raise PermanentProcessingError("configure both SenseVoice gap model and tokens")
    paths = (Path(model).resolve(), Path(tokens).resolve())
    if not all(path.is_file() for path in paths):
        raise PermanentProcessingError("configured SenseVoice gap model or tokens file is missing")
    return paths


def overlap_model_path():
    value = os.getenv("CONFERENCE_ASR_OVERLAP_MODEL", "").strip()
    if not value:
        return None
    path = Path(value).resolve()
    if not path.is_file():
        raise PermanentProcessingError("configured overlap segmentation model is missing")
    return path


class OverlapDetector:
    """Locate short overlapping speech in a local Pyannote segmentation-3.0 model."""
    def __init__(self, model):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
        metadata = self.session.get_modelmeta().custom_metadata_map
        if (metadata.get("model_type") != "pyannote-segmentation-3.0" or metadata.get("num_classes") != "7"
                or metadata.get("sample_rate") != str(SAMPLE_RATE)):
            raise PermanentProcessingError("overlap model must be Pyannote segmentation-3.0")
        self.window = int(metadata["window_size"])
        self.shift = int(metadata["receptive_field_shift"])
        self.center = int(metadata["receptive_field_size"]) / 2

    def windows(self, samples):
        import numpy as np

        spans = []
        step = self.window // 2
        for start in range(0, len(samples), step):
            audio = np.zeros(self.window, dtype=np.float32)
            available = samples[start:start + self.window]
            audio[:len(available)] = available
            logits = self.session.run(None, {"x": audio[None, None, :]})[0][0]
            scores = np.exp(logits - logits.max(axis=1, keepdims=True))
            overlap = scores[:, 4:].sum(axis=1) / scores.sum(axis=1)
            times = (start + self.center + np.arange(len(overlap)) * self.shift) / SAMPLE_RATE
            left = start / SAMPLE_RATE + (step / SAMPLE_RATE / 2 if start else 0)
            right = (start + step * 1.5) / SAMPLE_RATE
            for time in times[(times >= left) & (times < right) & (times < len(samples) / SAMPLE_RATE) & (overlap >= .3)]:
                time = float(time)
                if spans and time - spans[-1][1] <= .15:
                    spans[-1][1] = time
                else:
                    spans.append([time, time])
        return [(max(0, a - .1), min(len(samples) / SAMPLE_RATE, b + .1))
                for a, b in spans if .35 <= b - a <= 2]


def recover_overlap_confirmations(path, rows, detector, recognize, verify):
    """Add independently corroborated short confirmations without deleting main speech."""
    samples = decode(path)
    additions = []
    for start, end in detector.windows(samples):
        overlapping = [row for row in rows if row["start"] < end and row["end"] > start]
        if not overlapping:
            continue
        clip = samples[round(start * SAMPLE_RATE):round(end * SAMPLE_RATE)]
        try:
            text = recognize(clip).strip()
            word = normalized_speech(text).replace("對", "对")
            if word not in {"好", "行", "对", "是"}:
                continue
            if any(word in normalized_speech(row["text"]).replace("對", "对") for row in overlapping):
                continue
            other = normalized_speech(verify(clip, text)).replace("對", "对")
        except Exception as exc:
            logging.getLogger(__name__).warning("Overlap confirmation recheck unavailable (%s)", type(exc).__name__)
            continue
        if word == other:
            additions.append({"start": start, "end": end, "text": word + "。", "speaker_id": "Unknown",
                              "recovered_from_overlap": True})
    return sorted([*rows, *additions], key=lambda row: (row["start"], row["end"]))


def recover_voiced_gaps(samples, rows, recognize):
    """Recover speech in uncovered intervals, preserving every original row."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    options = VadOptions(min_speech_duration_ms=500, min_silence_duration_ms=350, speech_pad_ms=100)
    end_sample = len(samples)
    covered_until = 0
    gaps = []
    for row in sorted(rows, key=lambda row: row["start"]):
        if not row["text"].strip():
            continue
        start = max(0, min(end_sample, math.floor(row["start"] * SAMPLE_RATE)))
        end = max(start, min(end_sample, math.ceil(row["end"] * SAMPLE_RATE)))
        if start - covered_until >= 8 * SAMPLE_RATE:
            gaps.append((covered_until, start))
        covered_until = max(covered_until, end)
    if end_sample - covered_until >= 8 * SAMPLE_RATE:
        gaps.append((covered_until, end_sample))

    additions = []
    for gap_start, gap_end in gaps:
        speech = get_speech_timestamps(samples[gap_start:gap_end], options)
        windows = []
        max_samples = 20 * SAMPLE_RATE
        for span in speech:
            start = max(gap_start, gap_start + span["start"])
            end = min(gap_end, gap_start + span["end"])
            if windows and start - windows[-1][1] <= SAMPLE_RATE // 2 and end - windows[-1][0] <= max_samples:
                windows[-1][1] = max(windows[-1][1], end)
            else:
                for offset in range(start, end, max_samples):
                    windows.append([offset, min(end, offset + max_samples)])
        for start, end in windows:
            if end - start < SAMPLE_RATE:
                continue
            try:
                text = recognize(samples[start:end]).strip()
            except Exception as exc:
                logging.getLogger(__name__).warning("Speech gap recheck failed (%s)", type(exc).__name__)
                continue
            if len(re.sub(r"[^\w]", "", text)) < 2 or suspicious_text(text):
                continue
            additions.append({"start": start / SAMPLE_RATE, "end": end / SAMPLE_RATE,
                              "text": text, "recovered_from_gap": True})
    return sorted([*rows, *additions], key=lambda row: (row["start"], row["end"]))


def reconcile_gap_rows(path, rows, recognize):
    """Recheck only uncovered audio when independently decoded chunks overlap."""
    original = [row for row in rows if not row.get("recovered_from_gap")]
    recovered = sorted((row for row in rows if row.get("recovered_from_gap")),
                       key=lambda row: (row["start"], row["end"]))
    result = list(original)
    occupied = [(row["start"], row["end"]) for row in original if row["text"].strip()]
    for row in recovered:
        start, end = row["start"], row["end"]
        cursor, uncovered = start, []
        for left, right in sorted(occupied):
            if right <= cursor:
                continue
            if left >= end:
                break
            if left > cursor:
                uncovered.append((cursor, left))
            cursor = max(cursor, right)
            if cursor >= end:
                break
        if cursor < end:
            uncovered.append((cursor, end))
        if uncovered == [(start, end)]:
            result.append(row)
            occupied.append((start, end))
            continue
        for left, right in uncovered:
            if right - left < 1:
                continue
            try:
                samples = decode(path, left, right)
                text = recognize(samples).strip()
            except Exception as exc:
                logging.getLogger(__name__).warning("Speech gap boundary recheck failed (%s)", type(exc).__name__)
                continue
            if len(re.sub(r"[^\w]", "", text)) < 2 or suspicious_text(text):
                continue
            right = min(right, left + len(samples) / SAMPLE_RATE)
            if right - left < 1:
                continue
            result.append(dict(row, start=left, end=right, text=text))
            occupied.append((left, right))
    return sorted(result, key=lambda row: (row["start"], row["end"]))


class SenseVoiceGapRecovery:
    def __init__(self, model, tokens):
        import sherpa_onnx

        self.recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model), tokens=str(tokens), num_threads=2, language="auto", use_itn=True,
        )

    def recognize(self, samples):
        stream = self.recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        self.recognizer.decode_stream(stream)
        return re.sub(r"<\|[^|]+\|>", "", stream.result.text)

    def __call__(self, samples, rows):
        return recover_voiced_gaps(samples, rows, self.recognize)


class WhisperTranscriber:
    def __init__(self, model_dir, device):
        self.model_dir = model_dir
        self.language, self.hotwords, self.batch_size = asr_options()
        self.auto = device == "auto"
        if self.auto:
            import ctranslate2
            try:
                device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
            except RuntimeError:
                device = "cpu"
        try:
            self._load(device)
        except (RuntimeError, OSError):
            if not self.auto or device != "cuda":
                raise
            self._fallback()
        paths = gap_recovery_paths()
        self.gap_recovery = SenseVoiceGapRecovery(*paths) if paths else None

    def _load(self, device):
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        if device == "cuda" and os.name == "nt" and os.getenv("CUDA_PATH"):
            cuda_bin = Path(os.environ["CUDA_PATH"]) / "bin"
            if cuda_bin.is_dir():
                os.environ["PATH"] = str(cuda_bin) + os.pathsep + os.environ["PATH"]
        self.device = device
        self.model = WhisperModel(str(self.model_dir), device=device, compute_type="float16" if device == "cuda" else "int8")
        self.batch = BatchedInferencePipeline(model=self.model) if device == "cuda" else None

    def _fallback(self):
        logging.getLogger(__name__).warning("GPU unavailable, switching to CPU transcription")
        self.batch = self.model = None
        self._load("cpu")

    def __call__(self, path, *, extra_hotwords=""):
        samples = decode(path)
        try:
            rows = self._transcribe(samples)
            if extra_hotwords:
                rows = merge_glossary_rows(rows, self._transcribe(samples, extra_hotwords=extra_hotwords), extra_hotwords)
        except (RuntimeError, OSError):
            if not self.auto or self.device != "cuda":
                raise
            self._fallback()
            rows = self._transcribe(samples)
            if extra_hotwords:
                rows = merge_glossary_rows(rows, self._transcribe(samples, extra_hotwords=extra_hotwords), extra_hotwords)
        if self.gap_recovery:
            try:
                rows = recheck_uncertain_rows(samples, rows, self.gap_recovery.recognize, self.verify_audio)
                return self.gap_recovery(samples, rows)
            except Exception as exc:
                logging.getLogger(__name__).warning("Speech gap recovery unavailable (%s)", type(exc).__name__)
        return rows

    def verify_audio(self, samples, candidate):
        """Decode the exact audio span again without dropping speech through VAD."""
        chinese = sum("\u4e00" <= char <= "\u9fff" for char in candidate)
        language = "zh" if chinese > len(normalized_speech(candidate)) / 2 else None
        segments, _ = self.model.transcribe(samples, beam_size=3, temperature=0, vad_filter=False,
                                            word_timestamps=False, language=language,
                                            condition_on_previous_text=False)
        return "".join(segment.text for segment in segments).strip()

    def _transcribe(self, samples, *, extra_hotwords=""):
        options = dict(beam_size=3, temperature=0, vad_filter=True, word_timestamps=True,
                       condition_on_previous_text=False, vad_parameters={"min_silence_duration_ms": 500})
        if self.language:
            options["language"] = self.language
        hotwords = " ".join(value for value in (extra_hotwords, self.hotwords) if value)
        if hotwords:
            options["hotwords"] = hotwords
        if self.batch is not None:
            while self.batch is not None:
                try:
                    segments, _ = self.batch.transcribe(samples, batch_size=self.batch_size, **options)
                    segments = list(segments)
                    if not suspicious_transcript(segments):
                        return self._rows(segments)
                    logging.getLogger(__name__).info("Rechecking a low-confidence audio window")
                    break
                except RuntimeError as exc:
                    if "out of memory" not in str(exc).lower():
                        raise
                    if self.batch_size > 1:
                        self.batch_size = max(1, self.batch_size // 2)
                        logging.getLogger(__name__).warning("GPU batch reduced to %s", self.batch_size)
                    else:
                        self.batch = None
        options["vad_parameters"] = {"min_silence_duration_ms": 2000}
        segments, _ = self.model.transcribe(samples, **options)
        return self._rows(segments)

    def _rows(self, segments):
        rows = []
        for segment in segments:
            words = segment.words or []
            group = []
            for word in words:
                if group and (word.start - group[-1].end >= 0.7 or word.end - group[0].start > 8):
                    rows.append(self._span(group))
                    group = []
                group.append(word)
            if group:
                rows.append(self._span(group))
            elif not words:
                rows.append({"start": segment.start, "end": segment.end, "text": segment.text.strip(),
                             "_confidence": math.exp(min(0, segment.avg_logprob))})
        return rows

    @staticmethod
    def _span(words):
        return {"start": words[0].start, "end": words[-1].end,
                "text": "".join(word.word for word in words).strip(),
                "_confidence": sum(word.probability for word in words) / len(words)}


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


class AudioWindowReader:
    """Reuse bounded decoded PCM across chronological short audio reads."""

    def __init__(self, path, *, window_seconds=120, decoder=None):
        self.path = path
        self.window_seconds = window_seconds
        self.decoder = decoder or decode
        self.samples = None
        self.left = self.right = 0

    def read(self, start, end):
        left = max(0, round(start * SAMPLE_RATE))
        right = max(left, round(end * SAMPLE_RATE))
        if self.samples is None or left < self.left or right > self.right:
            self.left = left
            self.right = max(right, left + round(self.window_seconds * SAMPLE_RATE))
            self.samples = self.decoder(self.path, self.left / SAMPLE_RATE, self.right / SAMPLE_RATE)
        return self.samples[left - self.left:right - self.left]


def speaker_windows(rows):
    """Give short utterances nearby speech without crossing an audible pause."""
    first = 0
    while first < len(rows):
        stop = first + 1
        start, end = rows[first]["start"], rows[first]["end"]
        while stop < len(rows) and end - start < 3.2:
            candidate = rows[stop]
            if candidate["start"] - end > 0.35 or candidate["end"] - start > 5.0:
                break
            end = max(end, candidate["end"])
            stop += 1
        yield first, stop, start, end
        first = stop


def cluster_speaker_vectors(vectors, *, centered_threshold=0.12, raw_threshold=0.92, min_cluster_size=2):
    """Cluster L2-normalized speaker embeddings with room-bias centering and AHC."""
    import numpy as np
    from collections import Counter

    n = len(vectors)
    if n == 0:
        return []
    if n == 1:
        return [0]
    matrix = np.asarray(vectors, dtype=np.float32)
    raw_sim = matrix @ matrix.T
    upper = raw_sim[np.triu_indices(n, k=1)]
    # Subtract the meeting-wide mean only when the recording is long and varied enough
    # to contain multiple voices; short or single-speaker clips stay in raw cosine space.
    multi_speaker = n >= 8 and float(np.percentile(upper, 90) - np.percentile(upper, 10)) >= 0.05
    if multi_speaker:
        centered = matrix - matrix.mean(axis=0, keepdims=True)
        norms = np.linalg.norm(centered, axis=1, keepdims=True)
        unit = centered / np.maximum(norms, 1e-9)
        threshold = centered_threshold
    else:
        unit = matrix
        threshold = raw_threshold

    sim = unit @ unit.T
    np.fill_diagonal(sim, -np.inf)
    clusters = [[i] for i in range(n)]
    sizes = [1] * n
    active = list(range(n))
    while len(active) > 1:
        sub = sim[np.ix_(active, active)]
        ai, aj = divmod(int(np.argmax(sub)), len(active))
        if sub[ai, aj] < threshold:
            break
        i, j = active[ai], active[aj]
        if i > j:
            i, j = j, i
        ni, nj = sizes[i], sizes[j]
        for k in active:
            if k == i or k == j:
                continue
            merged = (ni * sim[i, k] + nj * sim[j, k]) / (ni + nj)
            sim[i, k] = sim[k, i] = merged
        clusters[i].extend(clusters[j])
        sizes[i] = ni + nj
        sim[j, :] = -np.inf
        sim[:, j] = -np.inf
        active.remove(j)

    assignments = [-1] * n
    cid = 0
    for root in active:
        if n > 6 and len(clusters[root]) < min_cluster_size:
            continue
        for idx in clusters[root]:
            assignments[idx] = cid
        cid += 1

    present = sorted({label for label in assignments if label >= 0})
    if len(present) >= 2:
        # Refine borderline segments against cluster centroids without creating new groups.
        for _ in range(5):
            centers = []
            for label in present:
                mean = unit[[i for i, item in enumerate(assignments) if item == label]].mean(axis=0)
                centers.append(mean / max(float(np.linalg.norm(mean)), 1e-9))
            scores = unit @ np.asarray(centers, dtype=np.float32).T
            updated = [present[int(np.argmax(scores[i]))] if assignments[i] >= 0 else -1 for i in range(n)]
            if updated == assignments:
                break
            assignments = updated
    counts = Counter(assignments)
    if n > 6:
        assignments = [label if label >= 0 and counts[label] >= min_cluster_size else -1 for label in assignments]
    return assignments


class SpeakerClusterer:
    """Cluster ASR utterance spans by WeSpeaker embeddings across an entire meeting."""

    def __init__(self, model):
        import sherpa_onnx

        if not model.is_file():
            raise PermanentProcessingError("configured WeSpeaker ONNX file is missing")
        try:
            self.centered_threshold = float(os.getenv("CONFERENCE_SPEAKER_CENTERED_THRESHOLD", "0.12"))
        except ValueError as exc:
            raise PermanentProcessingError("invalid speaker centered threshold") from exc
        if not 0 <= self.centered_threshold <= 1:
            raise PermanentProcessingError("speaker centered threshold must be between 0 and 1")
        threads = int(os.getenv("CONFERENCE_SPEAKER_THREADS", "0") or 0)
        if threads <= 0:
            threads = min(4, max(2, os.cpu_count() or 2))
        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(model), num_threads=threads)
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)

    def label(self, path, rows):
        import numpy as np

        vectors, bounds = [], []
        labelled = [dict(row, speaker_id="Unknown") for row in rows]
        # Reuse decoded audio within a bounded window rather than starting FFmpeg per utterance.
        samples, offset = None, 0
        for first, stop, start, end in speaker_windows(rows):
            if end - start < 1.2:
                continue
            stream = self.extractor.create_stream()
            if samples is None or start < offset or end > offset + len(samples) / 16000:
                offset = start
                samples = decode(path, offset, max(end, start + 300))
            stream.accept_waveform(16000, samples[round((start-offset)*16000):round((end-offset)*16000)])
            stream.input_finished()
            if not self.extractor.is_ready(stream):
                continue
            vector = np.asarray(self.extractor.compute(stream), dtype=np.float32)
            norm = np.linalg.norm(vector)
            if not np.isfinite(norm) or norm <= 0:
                continue
            vectors.append(vector / norm)
            bounds.append((first, stop))
        if not vectors:
            return labelled

        assignments = cluster_speaker_vectors(vectors, centered_threshold=self.centered_threshold)
        names = {}
        for cluster, (first, stop) in zip(assignments, bounds):
            if cluster < 0:
                continue
            number = names.setdefault(cluster, len(names) + 1)
            for index in range(first, stop):
                labelled[index]["speaker_id"] = f"Speaker_{number}"
        return labelled
