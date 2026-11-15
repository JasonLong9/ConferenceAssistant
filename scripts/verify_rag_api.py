"""Exercise the FastAPI/worker/index pipeline using synthetic input."""

import argparse
import os
import re
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from meeting_rag.agent_api import create_agent_app
from meeting_rag.processing import MaterialProcessor, TaskStore, run_worker
from meeting_rag.real_agent import DeepSeekJSON, open_milvus_service
from meeting_rag.reranker import OnnxReranker
from meeting_rag.search_cache import RedisSearchCache
from meeting_rag.vectors import OnnxBGEEmbedding


class FixtureModel:
    def complete_json(self, system, user):
        if "sufficient: boolean" in system:
            return {"sufficient": "Friday" in user and "budget" not in user,
                    "reason": "synthetic fixture", "retryable": False}
        if "supported:" in system:
            return {"supported": bool(re.search(r"release is on friday\b", user, re.IGNORECASE))}
        candidates = re.split(r"(?=\[retrieval_rank=\d+\])", user)
        transcript = next((block for block in candidates if "source_type=transcript" in block
                           and re.search(r"release is on friday\b", block, re.IGNORECASE)), None)
        chunk = re.search(r"chunk_id=([0-9a-f]{64})", transcript or user).group(1)
        return {"answer": "Release is on Friday.", "claims": [
            {"text": "Release is on Friday.", "citations": [chunk]},
        ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--milvus-uri", default="lite")
    parser.add_argument("--reranker-model", required=True)
    parser.add_argument("--real-model", action="store_true", help="send synthetic text to the configured DeepSeek API")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--audio-file", type=Path, help="synthetic WAV for real ASR and diarization")
    parser.add_argument("--expected-speakers", type=int, choices=(1, 2), default=2,
                        help="number of known speakers in the synthetic WAV")
    parser.add_argument("--jwt", action="store_true", help="use JWT and MySQL roles in an isolated test database")
    args = parser.parse_args()
    model = FixtureModel()
    if args.real_model:
        from dotenv import load_dotenv
        load_dotenv(args.env_file, override=False)
        model = DeepSeekJSON()
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        mysql_dsn = os.environ.get("CONFERENCE_MYSQL_TEST_DSN")
        if args.jwt:
            if not mysql_dsn:
                parser.error("--jwt requires CONFERENCE_MYSQL_TEST_DSN")
            from meeting_rag.mysql_tasks import MySQLTaskConnection
            with MySQLTaskConnection(mysql_dsn) as db:
                if db.execute("SHOW TABLES").fetchone():
                    parser.error("--jwt requires an empty MySQL test database")
        store = TaskStore(root / "queue.sqlite", root / "storage", mysql_dsn=mysql_dsn)
        uri = str(root / "milvus.db") if args.milvus_uri == "lite" else args.milvus_uri
        redis_url = os.environ.get("CONFERENCE_REDIS_TEST_URL")
        cache = RedisSearchCache.from_url(redis_url) if redis_url else None
        service = open_milvus_service(
            root / "rag", OnnxBGEEmbedding(local_files_only=True), uri, "api_smoke_" + uuid4().hex,
            token=os.getenv("CONFERENCE_MILVUS_TOKEN"), retrieval="rerank",
            reranker=OnnxReranker(args.reranker_model), mysql_dsn=mysql_dsn, search_cache=cache,
        )
        try:
            meeting = "synthetic-" + uuid4().hex
            tokens = {"synthetic-admin": None, "synthetic-reader": [meeting], "other-reader": ["other"]}
            auth = None
            if args.jwt:
                from secrets import token_hex
                from meeting_rag.auth import AuthStore
                auth = AuthStore(mysql_dsn, token_hex(32))
                password = token_hex(24)
                auth.set_user("admin", password, ["admin"], [])
            app = create_agent_app(service, model, processing_store=store, access_tokens=tokens, auth=auth)
            with TestClient(app) as client:
                def login(username, value):
                    if auth is None:
                        return {"Authorization": "Bearer " + username}
                    response = client.post("/api/auth/login", json={"username": username, "password": value})
                    response.raise_for_status()
                    return {"Authorization": "Bearer " + response.json()["access_token"]}

                if auth is not None:
                    client.headers.update(login("admin", password))
                    assert client.put("/api/auth/roles/demo-reader", json={"permissions": ["meetings:ask"]}).status_code == 200
                    for username, grant in (("synthetic-reader", meeting), ("other-reader", "other")):
                        assert client.put(f"/api/auth/users/{username}", json={
                            "password": password, "roles": ["demo-reader"], "meetings": [grant],
                        }).status_code == 200
                    reader = login("synthetic-reader", password)
                    other = login("other-reader", password)
                    assert "demo-reader" in client.get("/api/auth/roles").json()["roles"]
                    assert client.get("/api/auth/users", headers=reader).status_code == 403
                    wrong_password = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
                    assert wrong_password.status_code == 401
                    invalid = {"Authorization": reader["Authorization"] + ".invalid"}
                    assert client.post("/api/agent/ask", json={"question": "Friday?"}, headers=invalid).status_code == 401
                    import jwt
                    from meeting_rag.auth import AUDIENCE, ISSUER
                    now = int(time.time())
                    expired = jwt.encode({"sub": "synthetic-reader", "iss": ISSUER, "aud": AUDIENCE,
                                          "iat": now - 10, "exp": now - 1, "ver": 1},
                                         auth.secret, algorithm="HS256")
                    assert client.get("/api/agent/mode", headers={
                        "Authorization": "Bearer " + expired,
                    }).status_code == 401
                else:
                    client.headers.update(login("synthetic-admin", None))
                    reader = login("synthetic-reader", None)
                    other = login("other-reader", None)
                upload = ("minutes.txt", b"Release is on Friday.", "text/plain")
                if args.audio_file:
                    upload = ("synthetic.wav", args.audio_file.read_bytes(), "audio/wav")
                response = client.post("/api/process/upload", data={"meeting_id": meeting}, files={"file": upload})
                response.raise_for_status()
                task_id = response.json()["task_id"]
                assert run_worker(store, MaterialProcessor(store), once=True)
                status = client.get(f"/api/process/tasks/{task_id}")
                status.raise_for_status()
                assert status.json()["status"] == "succeeded"
                started = time.monotonic()
                while time.monotonic() - started < 120:
                    result = client.get(f"/api/process/tasks/{task_id}/result")
                    result.raise_for_status()
                    if result.json().get("index_status") == "ready":
                        break
                    time.sleep(0.2)
                else:
                    raise RuntimeError("background indexing did not publish the synthetic meeting")
                events = client.get(f"/api/process/tasks/{task_id}/events")
                events.raise_for_status()
                assert events.headers["content-type"].startswith("text/event-stream")
                assert '"index_status": "ready"' in events.text and '"done": true' in events.text
                if args.audio_file:
                    data = result.json()
                    speakers = {row["speaker_id"] for row in data["segments"]} - {"Unknown"}
                    assert len(speakers) == args.expected_speakers, [
                        (row["speaker_id"], row["start"], row["end"]) for row in data["segments"]
                    ]
                    assert all(row["end"] > row["start"] for row in data["segments"])
                    audio_sources = service.search("Friday", meeting, 5)
                    assert any(hit["speaker_id"] in speakers and hit["start_time"] is not None for hit in audio_sources)
                meetings = client.get("/api/agent/meetings/page")
                meetings.raise_for_status()
                assert meeting in {row["meeting_id"] for row in meetings.json()["meetings"]}
                query = {"meeting_id": meeting, "question": "When is release?"}
                if args.audio_file:
                    query["question"] = "According to the timestamped transcript, when is the release? Cite a transcript excerpt with a speaker and time range."
                assert client.post("/api/agent/ask", json=query, headers={"Authorization": ""}).status_code == 401
                assert client.post("/api/agent/ask", json=query, headers=other).status_code == 404
                assert client.get("/api/agent/meetings/page", headers=reader).status_code == 403
                response = client.post("/api/agent/ask", json=query, headers=reader)
                response.raise_for_status()
                answer = response.json()
                assert answer["status"] == "answered" and answer["citations"], (
                    answer.get("failure_reason"), answer.get("evidence_reason")
                )
                assert answer["sources"][0]["meeting_id"] == meeting
                assert "friday" in answer["answer"].lower()
                if args.audio_file:
                    timed_sources = [source for source in answer["sources"]
                                     if source["chunk_id"] in answer["citations"]
                                     and source["source_type"] == "transcript"
                                     and source["meeting_id"] == meeting
                                     and source["speaker_id"] in speakers
                                     and source["start_time"] is not None
                                     and source["end_time"] is not None
                                     and 0 <= source["start_time"] < source["end_time"]
                                     and "friday" in source["content"].lower()]
                    assert timed_sources, "answer lacks a cited timestamped transcript supporting Friday"
                    source = timed_sources[0]
                    print(f"Audio citation: {source['chunk_id']} | {source['speaker_id']} | "
                          f"{source['start_time']:.2f}–{source['end_time']:.2f}s | {source['content']}")
                response = client.post("/api/agent/ask", json={"meeting_id": meeting, "question": "What is the budget?"})
                response.raise_for_status()
                assert response.json()["status"] == "abstained", response.json().get("failure_reason")
                if cache is not None:
                    ready = service.db.execute("SELECT ready_version FROM meetings WHERE meeting_id=?", (meeting,)).fetchone()[0]
                    key = cache.key(service.cache_dataset, service.index.identity, query["question"],
                                    meeting, 12, [ready], frozenset([meeting]))
                    assert cache.client.exists(key)
                    assert 0 < cache.client.ttl(key) <= cache.ttl_seconds
                if auth is not None:
                    assert client.put("/api/auth/roles/demo-reader", json={
                        "permissions": ["tasks:read"],
                    }).status_code == 200
                    assert client.post("/api/agent/ask", json=query, headers=reader).status_code == 403
                    assert client.post("/api/auth/logout", headers=reader).status_code == 204
                    assert client.get("/api/agent/mode", headers=reader).status_code == 401
                    assert client.delete("/api/auth/users/other-reader").status_code == 204
                    assert client.get("/api/agent/mode", headers=other).status_code == 401
                mode = "deepseek" if args.real_model else "fixture"
                print(f"model={mode}, audio={bool(args.audio_file)}, redis={bool(cache)}, jwt={bool(auth)}: "
                      "upload, worker, indexing, SSE, access scope, reranking, citation and abstention passed")
        finally:
            try:
                service.index.client.drop_collection(service.index.name)
            finally:
                service.close()
                if cache is not None:
                    cache.close()


if __name__ == "__main__":
    main()
