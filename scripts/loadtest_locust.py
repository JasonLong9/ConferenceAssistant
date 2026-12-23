"""Locust load test for ConferenceAssistant Agent API.

Example:
    $env:CA_USERNAME="loadtest_user"
    $env:CA_PASSWORD="..."
    $env:CA_MEETING_ID="..."
    locust -f scripts/loadtest_locust.py --host http://127.0.0.1:8090 --headless -u 100 -r 20 -t 30s
"""
from __future__ import annotations

import os
from locust import HttpUser, between, task


class ConferenceUser(HttpUser):
    wait_time = between(0.2, 1.0)
    token = ""
    meeting_id = ""

    def on_start(self):
        username = os.getenv("CA_USERNAME", "")
        password = os.getenv("CA_PASSWORD", "")
        self.meeting_id = os.getenv("CA_MEETING_ID", "")
        if username and password:
            resp = self.client.post("/api/auth/login", json={"username": username, "password": password})
            if resp.status_code == 200:
                self.token = resp.json().get("access_token", "")

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    @task(5)
    def list_meetings_page(self):
        self.client.get("/api/agent/meetings/page?limit=20&archived=false", headers=self._headers())

    @task(3)
    def check_mode(self):
        self.client.get("/api/agent/mode", headers=self._headers())

    @task(2)
    def check_tasks(self):
        self.client.get("/api/process/tasks?limit=10", headers=self._headers())

    @task(1)
    def scrape_metrics(self):
        self.client.get("/metrics")

    @task(1)
    def ask_overview_or_rag(self):
        if not self.meeting_id or not self.token:
            return
        if os.getenv("CA_ENABLE_LLM_ASK", "0") != "1":
            return
        self.client.post(
            "/api/agent/ask",
            headers=self._headers(),
            json={"meeting_id": self.meeting_id, "question": "总结会议的核心内容"},
            timeout=120,
        )
