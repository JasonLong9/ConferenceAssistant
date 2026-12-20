import sys
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from meeting_rag.processing import MaterialProcessor, TaskStore, run_worker


def main():
    db_path, storage, mode = sys.argv[1:]
    store = TaskStore(db_path, storage)
    calls_path = Path(storage) / "asr-calls.txt"
    fail_marker = Path(storage) / "failed-once"

    def segmenter(path, work_dir, seconds, overlap):
        work_dir.mkdir(parents=True, exist_ok=True)
        result = []
        for index in range(2):
            clip = work_dir / f"{index}.wav"
            clip.write_bytes(b"deterministic clip")
            result.append({"segment_id": f"{index:06d}", "path": str(clip), "start": index * 2.0,
                           "end": (index + 1) * 2.0, "decode_start": index * 2.0, "decode_end": (index + 1) * 2.0})
        return result

    def transcriber(path):
        index = 0 if path.endswith("0.wav") else 1
        with calls_path.open("a", encoding="ascii") as stream:
            stream.write(str(index) + "\n")
        if mode == "crash" and index == 1:
            os._exit(17)
        if mode == "slow":
            time.sleep(0.6)
        if mode == "interrupt" and index == 1 and not fail_marker.exists():
            fail_marker.write_text("done", encoding="ascii")
            raise RuntimeError("intentional process interruption")
        return [{"start": 0.1, "end": 0.8, "text": f"spoken-{index}"}]

    run_worker(store, MaterialProcessor(store, transcriber=transcriber, segmenter=segmenter, segment_seconds=3),
               once=True, lease_seconds=1.25, heartbeat_seconds=0.15)


if __name__ == "__main__":
    main()
