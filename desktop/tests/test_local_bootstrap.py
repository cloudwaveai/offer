"""Real desktop routes with disposable state; no DB startup or platform traffic."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from desktop import state


class LocalBootstrapTest(unittest.TestCase):
    def test_host_bootstrap_protects_local_session_and_logout(self):
        from app.config import settings
        from desktop.server import create_application
        from desktop.cli.client import load_session

        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
                'OFFER_DESKTOP_DATA': directory, 'OFFER_AUTH_MODE': 'local'}):
            root = Path(directory)
            config = state.initialize()
            state.write_json(root / 'runtime.json', {
                'server_port': 12345, 'bootstrap_token': 'test-host-bootstrap'})
            with patch.object(settings, 'field_enc_key', config['field_enc_key']), \
                    patch('app.main.app', FastAPI()), \
                    patch('desktop.oa_auth.OAIdentity.request', side_effect=AssertionError('external auth')):
                app = create_application(auth_dispatch=lambda *args: None,
                                         platform_dispatch=lambda *args: None)
                # No lifespan: database migrations and collection workers are out of scope.
                client = TestClient(app)
                self.addCleanup(client.close)
                self.assertEqual(client.get('/api/desktop/settings').status_code, 401)
                self.assertEqual(client.post('/api/desktop/session').status_code, 401)
                headers = {'X-Desktop-Token': 'test-host-bootstrap'}
                response = client.post('/api/desktop/session', headers=headers)
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                self.assertFalse(data['requires_oa'])
                token = data['token']
                self.assertTrue(token)
                self.assertEqual(load_session(root), token)
                self.assertNotIn(token, (root / 'local-session.json').read_text())
                self.assertFalse((root / 'oa-session.json').exists())
                self.assertEqual(client.post('/api/desktop/session', headers=headers).status_code, 401)
                bearer = {'Authorization': 'Bearer ' + token}
                self.assertEqual(client.get('/api/desktop/auth/me', headers=bearer).status_code, 200)
                self.assertEqual(client.get('/api/desktop/settings', headers=bearer).status_code, 200)
                self.assertEqual(client.post('/api/desktop/auth/logout', headers=bearer).status_code, 200)
                self.assertFalse((root / 'local-session.json').exists())
                self.assertEqual(client.get('/api/desktop/settings', headers=bearer).status_code, 401)


if __name__ == '__main__':
    unittest.main()
