"""Fetch the frozen public human-transcript clips, retaining transcripts locally."""
import argparse
import json
import re
import subprocess
import sys
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from meeting_rag.media import media_tool


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    manifest = json.loads((ROOT / "eval_data/p2_expanded_meetings.json").read_text("utf-8"))
    wanted = {idx for item in manifest["public"] for idx in item["rows"]}
    metadata = {}
    for offset in sorted({idx // 100 * 100 for idx in wanted}):
        path = args.output / f"rows-{offset}.json"
        missing_audio = any(not (args.output / f"{idx}.wav").exists() for idx in wanted if idx // 100 * 100 == offset)
        if not path.exists() or missing_audio:
            response = requests.get("https://datasets-server.huggingface.co/rows", params={
                "dataset": "OpenFormosa/parliament", "config": "default", "split": "train", "offset": offset, "length": 100}, timeout=90)
            response.raise_for_status()
            path.write_text(json.dumps(response.json(), ensure_ascii=False), "utf-8")
        for entry in json.loads(path.read_text("utf-8"))["rows"]:
            if entry["row_idx"] in wanted:
                metadata[entry["row_idx"]] = entry["row"]
    for item in manifest["public"]:
        if [metadata[idx]["segment_id"] for idx in item["rows"]] != item["segment_ids"]:
            raise ValueError(f"dataset row ordering changed for {item['id']}; verify original segment IDs")

    def download(index):
        row = metadata[index]
        target = args.output / f"{index}.wav"
        if not target.exists():
            response = requests.get(row["audio"][0]["src"], timeout=90)
            response.raise_for_status()
            raw = args.output / f"{index}.media"
            raw.write_bytes(response.content)
            subprocess.run([media_tool("ffmpeg"), "-v", "error", "-y", "-i", str(raw), "-ac", "1", "-ar", "16000",
                            "-c:a", "pcm_s16le", str(target)], check=True, capture_output=True)
        return index, target

    with ThreadPoolExecutor(max_workers=4) as pool:
        clips = dict(pool.map(download, sorted(wanted)))
    prepared = {}
    for item in manifest["public"]:
        offset, references = 0, []
        target = args.output / f"{item['id']}.wav"
        with wave.open(str(target), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            for index in item["rows"]:
                row = metadata[index]
                with wave.open(str(clips[index]), "rb") as source:
                    frames = source.readframes(source.getnframes())
                    duration = source.getnframes() / 16000
                output.writeframes(frames)
                references.append({"row": index, "segment_id": row["segment_id"], "date": row["session_date"],
                                   "start": offset, "end": offset + duration,
                                   "text": re.sub(r"\s+", "", row["human_transcript"])})
                offset += duration
                output.writeframes(b"\0" * 16000)
                offset += .5
        prepared[item["id"]] = {"path": str(target.resolve()), "reference": references, "duration": offset}
        print(item["id"], round(offset, 2), len(references), flush=True)
    (args.output / "prepared.json").write_text(json.dumps(prepared, ensure_ascii=False, indent=2), "utf-8")


if __name__ == "__main__":
    main()
