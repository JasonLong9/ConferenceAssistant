import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from meeting_rag.agent_api import create_agent_app
from meeting_rag.auth_api import TASK_STREAM_PERMISSIONS


class AgentApiTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.service = SimpleNamespace(db=FakeDB())

        def factory(service, client, **kwargs):
            self.calls.append(kwargs)
            return FakeGraph()
        self.app = create_agent_app(self.service, object(), graph_factory=factory)
        self.client = TestClient(self.app)

    def test_answer_and_source_metadata(self):
        response = self.client.post('/api/agent/ask', json={'question': '问题', 'meeting_id': 'm1'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['status'], 'answered')
        self.assertEqual(body['sources'][0]['chunk_id'], 'c1')
        self.assertEqual(body['sources'][0]['start_time'], 0.0)
        self.assertEqual(body['claims'][0]['citation_chunk_id'], 'c1')

    def test_audio_session_cookie_allows_only_authorized_native_ranges(self):
        import tempfile
        from pathlib import Path
        from meeting_rag.processing import TaskStore
        from meeting_rag.auth_api import AUDIO_SESSION_COOKIE

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = TaskStore(root / "jobs.sqlite3", root / "storage")
            tid = store.submit_file("m1", "meeting.wav", b"RIFF" + bytes(128))
            store.claim("test")
            store.finish(tid, {"meeting_id": "m1", "segments": []}, "test")
            path = f"/api/process/tasks/{tid}/audio"
            auth = Mock()
            auth.authenticate.side_effect = lambda token: (
                ("operator", TASK_STREAM_PERMISSIONS, None) if token == "valid-jwt" else None
            )
            client = TestClient(create_agent_app(self.service, object(), processing_store=store, auth=auth))
            self.assertEqual(client.post(path + "/session").status_code, 401)
            started = client.post(path + "/session", headers={"Authorization": "Bearer valid-jwt"})
            self.assertEqual(started.status_code, 204)
            self.assertIn("HttpOnly", started.headers["set-cookie"])
            self.assertIn(f"Path={path}", started.headers["set-cookie"])
            self.assertEqual(client.get(path, headers={"Range": "bytes=0-7"}).status_code, 206)
            self.assertEqual(client.get("/api/auth/me", headers={"Cookie": f"{AUDIO_SESSION_COOKIE}=valid-jwt"}).status_code, 401)
            self.assertEqual(client.get(path, headers={"Authorization": "Bearer invalid"}).status_code, 401)
            auth.authenticate.side_effect = None
            auth.authenticate.return_value = None
            self.assertEqual(client.get(path, headers={"Range": "bytes=0-7"}).status_code, 401)

            token_client = TestClient(create_agent_app(self.service, object(), processing_store=store,
                                                      access_tokens={"all": None, "limited": ["m1"]}))
            denied = token_client.post(path + "/session", headers={"Authorization": "Bearer limited"})
            self.assertEqual(denied.status_code, 403)
            self.assertEqual(token_client.post(path + "/session", headers={"Authorization": "Bearer all"}).status_code, 204)
            self.assertEqual(token_client.get(path, headers={"Range": "bytes=4-15"}).status_code, 206)
            self.assertEqual(token_client.get("/api/agent/mode").status_code, 401)

    def test_abstain_and_error_are_distinct(self):
        FakeGraph.mode = 'abstain'
        self.assertEqual(self.client.post('/api/agent/ask', json={'question': '问题'}).json()['status'], 'abstained')
        FakeGraph.mode = 'error'
        response = self.client.post('/api/agent/ask', json={'question': '问题'})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json()['detail'], 'agent request failed')
        FakeGraph.mode = 'answer'

    def test_invalid_and_unknown_meeting(self):
        self.assertEqual(self.client.post('/api/agent/ask', json={'question': ' '}).status_code, 422)
        self.assertEqual(self.client.post('/api/agent/ask', json={'question': '问题', 'meeting_id': 'missing'}).status_code, 404)

    def test_cross_meeting_selection_history_and_grants(self):
        import tempfile
        from pathlib import Path
        from meeting_rag.qa_history import QAHistoryStore

        with tempfile.TemporaryDirectory() as tmp:
            history = QAHistoryStore(Path(tmp) / 'qa.sqlite3')
            api = TestClient(create_agent_app(self.service, object(),
                graph_factory=lambda *args, **kwargs: FakeGraph(), qa_history=history,
                access_tokens={'full': None, 'limited': ['m1']}))
            headers = {'Authorization': 'Bearer full'}
            payload = {'question': '两场会议讨论了什么', 'meeting_ids': ['m2', 'm1']}
            denied = api.post('/api/agent/ask', json=payload, headers={'Authorization': 'Bearer limited'})
            self.assertEqual(denied.status_code, 404)
            answer = api.post('/api/agent/ask', json=payload, headers=headers)
            self.assertEqual(answer.status_code, 200)
            self.assertEqual(answer.json()['meeting_ids'], ['m1', 'm2'])
            route = '/api/agent/history?meeting_ids=m1&meeting_ids=m2'
            self.assertEqual(len(api.get(route, headers=headers).json()['turns']), 1)
            self.assertEqual(api.get('/api/agent/history?meeting_id=m1', headers=headers).json()['turns'], [])
            self.assertEqual(api.post('/api/agent/ask', json=dict(payload, meeting_id='m1'), headers=headers).status_code, 422)
            self.assertEqual(history.delete_meeting('m2'), 1)
            self.assertEqual(api.get(route, headers=headers).json()['turns'], [])

    def test_page_exists(self):
        response = self.client.get('/api/agent')
        self.assertEqual(response.status_code, 200)
        self.assertIn('会议 Agent 问答', response.text)

    def test_usage_metrics_require_global_task_permission(self):
        meter = SimpleNamespace(model="fixture", usage_snapshot=lambda: {"requests": 3, "prompt_tokens": 42})
        auth = Mock()
        auth.authenticate.side_effect = lambda supplied: (
            ("admin", TASK_STREAM_PERMISSIONS, None) if supplied == "admin-fixture"
            else ("reader", {"meetings:ask"}, frozenset({"m1"})) if supplied == "reader-fixture" else None
        )
        client = TestClient(create_agent_app(self.service, meter, auth=auth))
        self.assertEqual(client.get("/api/agent/metrics").status_code, 401)
        self.assertEqual(client.get("/api/agent/metrics", headers={"Authorization": "Bearer reader-fixture"}).status_code, 403)
        allowed = client.get("/api/agent/metrics", headers={"Authorization": "Bearer admin-fixture"})
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(allowed.json()["usage"], {"requests": 3, "prompt_tokens": 42})

    def test_oversized_recording_part_is_rejected_before_storage(self):
        store = Mock()
        client = TestClient(create_agent_app(self.service, object(), processing_store=store))
        with patch('meeting_rag.agent_api.RECORDING_PART_MAX_BYTES', 4):
            result = client.post('/api/process/recordings/test/parts', data={'sequence': '0'},
                                 files={'file': ('part.webm', b'12345')})
        self.assertEqual(result.status_code, 413)
        store.save_part.assert_not_called()

    def test_login_limit_applies_before_password_verification(self):
        auth = Mock()
        auth.login.return_value = None
        client = TestClient(create_agent_app(self.service, object(), auth=auth))
        with patch('meeting_rag.auth_api.time', SimpleNamespace(monotonic=lambda: 100)):
            for _ in range(5):
                response = client.post('/api/auth/login', json={'username': 'Alice', 'password': 'wrong'})
                self.assertEqual(response.status_code, 401)
            response = client.post('/api/auth/login', json={'username': 'ALICE', 'password': 'wrong'},
                                   headers={'X-Forwarded-For': '192.0.2.10'})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers['Retry-After'], '60')
        self.assertEqual(auth.login.call_count, 5)
        with patch('meeting_rag.auth_api.time', SimpleNamespace(monotonic=lambda: 160)):
            response = client.post('/api/auth/login', json={'username': 'Alice', 'password': 'wrong'})
        self.assertEqual(response.status_code, 401)

    def test_open_stream_closes_when_credentials_or_permissions_are_lost(self):
        identity = ('admin', TASK_STREAM_PERMISSIONS, None)
        task = {'task_id': 'task', 'status': 'running', 'stage': 'indexing', 'progress': 50}
        for invalid in (None, ('admin', {'tasks:read'}, frozenset())):
            with self.subTest(invalid=invalid):
                auth = Mock()
                auth.authenticate.side_effect = [identity, identity, invalid]
                store = Mock()
                store.get_task.return_value = task
                store.task_progress.return_value = (task, 'pending')
                client = TestClient(create_agent_app(self.service, object(), processing_store=store, auth=auth))
                with patch('meeting_rag.agent_api.SSE_AUTH_INTERVAL', 0):
                    response = client.get('/api/process/tasks/task/events',
                                          headers={'Authorization': 'Bearer test-token'})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text.count('event: progress'), 1)
                self.assertTrue(response.text.endswith('event: auth-expired\ndata: {"code":"auth_expired"}\n\n'))
                store.task_progress.assert_called_once_with('task')

    def test_auth_me_returns_current_identity(self):
        auth = Mock()
        auth.authenticate.return_value = ('alice', {'meetings:ask', 'meetings:list', 'meetings:all'}, None)
        client = TestClient(create_agent_app(self.service, object(), auth=auth))
        response = client.get('/api/auth/me', headers={'Authorization': 'Bearer tok'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            'username': 'alice',
            'permissions': ['meetings:all', 'meetings:ask', 'meetings:list'],
            'scoped': False,
        })

    def test_recent_tasks_endpoint_works_without_meeting_id(self):
        import tempfile
        from pathlib import Path
        from meeting_rag.processing import TaskStore

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = TaskStore(root / 'jobs.sqlite3', root / 'storage')
            tid = store.submit_file('m-recent', 'notes.txt', b'hello world')
            client = TestClient(create_agent_app(self.service, object(), processing_store=store))
            response = client.get('/api/process/tasks?limit=10')
            self.assertEqual(response.status_code, 200)
            tasks = response.json()['tasks']
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]['task_id'], tid)
            self.assertEqual(tasks[0]['meeting_id'], 'm-recent')

    def test_qa_history_persists_per_user_and_meeting(self):
        import tempfile
        from pathlib import Path
        from meeting_rag.qa_history import QAHistoryStore

        with tempfile.TemporaryDirectory() as tmp:
            history = QAHistoryStore(Path(tmp) / 'qa.sqlite3')
            client = TestClient(create_agent_app(
                self.service, object(), graph_factory=lambda *a, **kw: FakeGraph(), qa_history=history
            ))
            ask_res = client.post('/api/agent/ask', json={'question': '核心内容是什么', 'meeting_id': 'm1'})
            self.assertEqual(ask_res.status_code, 200)
            turn_id = ask_res.json()['turn_id']
            listed = client.get('/api/agent/history?meeting_id=m1').json()['turns']
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]['turn_id'], turn_id)
            self.assertEqual(client.get('/api/agent/history?meeting_id=other').json()['turns'], [])
            self.assertEqual(client.delete(f'/api/agent/history/{turn_id}').status_code, 204)
            self.assertEqual(client.get('/api/agent/history?meeting_id=m1').json()['turns'], [])
            client.post('/api/agent/ask', json={'question': '问题二', 'meeting_id': 'm1'})
            self.assertEqual(client.delete('/api/agent/history?meeting_id=m1').status_code, 204)
            self.assertEqual(client.get('/api/agent/history?meeting_id=m1').json()['turns'], [])

    def test_meeting_search_rename_and_delete(self):
        import tempfile
        from pathlib import Path
        from meeting_rag.qa_history import QAHistoryStore

        renamed = []
        deleted = []
        def list_meetings(limit=50, cursor=None, query=None):
            return {'meetings': [{'meeting_id': 'm1', 'meeting_name': query or '测试会议', 'status': 'ready', 'updated_at': '2026-12-20 12:00:00.000000'}], 'next_cursor': None}
        def rename_meeting(meeting_id, name):
            if meeting_id != 'm1':
                raise KeyError('meeting not found')
            renamed.append((meeting_id, name))
            return {'meeting_id': meeting_id, 'meeting_name': name, 'status': 'ready', 'updated_at': '2026-12-20 12:01:00.000000'}
        def delete_meeting(meeting_id):
            if meeting_id != 'm1':
                return False
            deleted.append(meeting_id)
            return True
        service = SimpleNamespace(db=FakeDB(), list_meetings=list_meetings, rename_meeting=rename_meeting, delete_meeting=delete_meeting)
        with tempfile.TemporaryDirectory() as tmp:
            history = QAHistoryStore(Path(tmp) / 'qa.sqlite3')
            history.save_turn('anonymous', 'm1', '问题', {'status': 'answered', 'answer': '回答', 'sources': []})
            client = TestClient(create_agent_app(service, object(), qa_history=history))
            self.assertEqual(client.get('/api/agent/meetings/page?q=关键词').json()['meetings'][0]['meeting_name'], '关键词')
            self.assertEqual(client.patch('/api/agent/meetings/missing', json={'meeting_name': '新名字'}).status_code, 404)
            patch_res = client.patch('/api/agent/meetings/m1', json={'meeting_name': '新会议名'})
            self.assertEqual(patch_res.status_code, 200)
            self.assertEqual(patch_res.json()['meeting_name'], '新会议名')
            self.assertEqual(client.delete('/api/agent/meetings/missing').status_code, 404)
            self.assertEqual(client.delete('/api/agent/meetings/m1').status_code, 204)
            self.assertEqual(deleted, ['m1'])
            self.assertEqual(history.list_turns('anonymous', 'm1'), [])

    def test_contextualize_question_skips_standalone_and_rewrites_followup(self):
        from meeting_rag.real_agent import contextualize_question

        client = Mock()
        client.complete_json.return_value = {'question': '市场部后续需要拓展哪些销售渠道？'}
        standalone = '请列出本次会议中所有部门分别负责提交的材料和截止时间'
        self.assertEqual(contextualize_question(client, standalone, [{'question': 'q', 'answer': 'a'}]), standalone)
        client.complete_json.assert_not_called()
        rewritten = contextualize_question(client, '那渠道呢？', [{'question': '市场部要做什么调查', 'answer': '发放问卷'}])
        self.assertEqual(rewritten, '市场部后续需要拓展哪些销售渠道？')
        client.complete_json.assert_called_once()


class FakeDB:
    def execute(self, sql, params=()):
        meeting = params[0] if params else None
        if 'meeting_name' in sql:
            return FakeCursor(FakeRow(('测试会议',)) if meeting in {'m1', 'm2'} else None)
        return FakeCursor(FakeRow((1,)) if meeting in {'m1', 'm2'} else None)


class FakeRow:
    def __init__(self, values): self.values = values
    def __getitem__(self, index): return self.values[index]


class FakeCursor:
    def __init__(self, row): self.row = row
    def fetchone(self): return self.row


class FakeGraph:
    mode = 'answer'
    def invoke(self, state, config):
        if self.mode == 'error': raise RuntimeError('hidden')
        if self.mode == 'abstain': return {'status': 'abstained', 'answer': '资料不足', 'retry_count': 1, 'trace': [], 'retrieval_results': [], 'citation_checks': []}
        return {'status': 'answered', 'answer': '回答 [c1]', 'retry_count': 0, 'trace': [{'node': 'retrieve', 'top_k': 3}], 'retrieval_results': [{'chunk_id': 'c1', 'meeting_id': 'm1', 'meeting_name': '测试会议', 'source_type': 'transcript', 'speaker_id': 'Speaker_1', 'start_time': 0.0, 'end_time': 11.0, 'content': '原文'}], 'citations': ['c1'], 'citation_checks': [{'claim': '回答', 'resolved_chunk_id': 'c1', 'id_valid': True, 'semantic_support': True}]}
