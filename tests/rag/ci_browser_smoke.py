"""Serve the built frontend and deterministic API for an offline browser check."""
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from meeting_rag.agent_api import create_agent_app
from meeting_rag.mock_demo import _Graph, _Service
from meeting_rag.processing import TaskStore


class SmokeService(_Service):
    def list_meetings(self, **kwargs):
        return {"meetings": [{"meeting_id": "mock-meeting", "meeting_name": "Mock Planning Meeting",
                              "status": "ready", "updated_at": "2026-01-01"}], "next_cursor": None}


def main():
    token = secrets.token_urlsafe(24)
    port = int(os.environ.get("CI_TEST_PORT", "18190"))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        app = create_agent_app(SmokeService(), object(), graph_factory=lambda *a, **k: _Graph(),
                               processing_store=TaskStore(path / "jobs.sqlite3", path / "storage"),
                               access_tokens={token: None}, frontend_dir=ROOT / "frontend/dist")
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                if time.monotonic() > deadline:
                    raise TimeoutError("smoke API did not start")
                time.sleep(.1)
            subprocess.run(["node", str(ROOT / "tests/rag/ci_browser_smoke.cjs")],
                           cwd=ROOT, env=dict(os.environ, CI_TEST_TOKEN=token, CI_TEST_URL=f"http://127.0.0.1:{port}"),
                           check=True, timeout=60)
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
