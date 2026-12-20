"""Measure repeated FFmpeg seeking against the bounded PCM reader on real spans."""
import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from meeting_rag.audio_speakers import AudioWindowReader, decode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    payload = json.loads(args.report.read_text(encoding="utf-8"))
    rows = payload.get("holdout", payload).get("result", payload)["segments"]
    spans = [(row["start"], row["end"]) for row in rows if row.get("end", 0) > row.get("start", 0)]
    if not spans:
        raise ValueError("no timed audio spans")
    start = time.perf_counter()
    originals = [decode(args.audio, a, b) for a, b in spans]
    direct_seconds = time.perf_counter() - start
    reads = 0
    def counted_decoder(path, a, b):
        nonlocal reads
        reads += 1
        return decode(path, a, b)
    reader = AudioWindowReader(args.audio, decoder=counted_decoder)
    start = time.perf_counter()
    cached = [reader.read(a, b) for a, b in spans]
    cache_seconds = time.perf_counter() - start
    exact = sum(np.array_equal(a, b) for a, b in zip(originals, cached))
    same_length = sum(len(a) == len(b) for a, b in zip(originals, cached))
    print(json.dumps({"spans": len(spans), "direct_decodes": len(spans), "cached_decodes": reads,
                      "direct_seconds": round(direct_seconds, 3), "cached_seconds": round(cache_seconds, 3),
                      "exact_sample_matches": int(exact), "same_length": int(same_length)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
