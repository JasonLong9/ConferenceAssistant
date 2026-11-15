import unittest
from fastapi.testclient import TestClient
from meeting_rag.mock_demo import create_mock_app

class MockDemoTests(unittest.TestCase):
    def setUp(self): self.client = TestClient(create_mock_app())
    def test_mode_and_meeting(self):
        self.assertEqual(self.client.get('/api/agent/mode').json(), {'mock': True})
        self.assertEqual(self.client.get('/api/agent/meetings').json()['meetings'][0]['meeting_id'], 'mock-meeting')
    def ask(self, question):
        return self.client.post('/api/agent/ask', json={'question': question, 'meeting_id': 'mock-meeting'}).json()
    def test_three_deterministic_scenarios(self):
        ok = self.ask('What is the agenda?')
        self.assertEqual(ok['status'], 'answered'); self.assertEqual(ok['citations'], ['mock-chunk-001'])
        self.assertEqual(ok['sources'][0]['start_time'], 0.0)
        abstain = self.ask('unknown information')
        self.assertEqual(abstain['status'], 'abstained'); self.assertEqual(abstain['answer'], '')
        self.assertEqual(abstain['sources'], [])
        response = self.client.post('/api/agent/ask', json={'question': 'trigger error', 'meeting_id': 'mock-meeting'})
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('answer', response.json())

if __name__ == '__main__': unittest.main()
