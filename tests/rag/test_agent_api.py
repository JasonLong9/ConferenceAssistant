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

    def test_page_exists(self):
        response = self.client.get('/api/agent')
        self.assertEqual(response.status_code, 200)
        self.assertIn('会议 Agent 问答', response.text)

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


class FakeDB:
    def execute(self, sql, params=()):
        meeting = params[0] if params else None
        if 'meeting_name' in sql:
            return FakeCursor(FakeRow(('测试会议',)) if meeting == 'm1' else None)
        return FakeCursor(FakeRow((1,)) if meeting == 'm1' else None)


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
