import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from desktop.local_identity import LocalIdentity
from desktop.oa_auth import create_router


class LocalIdentityTest(unittest.TestCase):
    def test_tokens_are_random_and_never_accept_foreign_or_old_credentials(self):
        first, second = LocalIdentity(), LocalIdentity()
        self.assertNotEqual(first.token, second.token)
        for token in ('', 'verified-tv-token', first.token, '中文', None):
            with self.assertRaises(HTTPException):
                second.member(token)
        self.assertEqual(second.member(second.token)['role'], 'admin')

    def test_routes_work_offline_and_logout_revokes_access(self):
        identity = LocalIdentity()
        app = FastAPI()
        actions = []
        app.include_router(create_router(identity, lambda *args: actions.append(args)))
        with patch('httpx.Client.request', side_effect=AssertionError('external request')):
            self.assertEqual(identity.member(identity.token)['id'], 'local-owner')
            with self.assertRaises(HTTPException):
                identity.start()
        with TestClient(app) as client:
            prefix = '/api/desktop/auth'
            status = client.get(prefix + '/status').json()
            self.assertEqual(status, {'mode': 'local', 'feishu_ready': False})
            self.assertNotIn(identity.token, str(status))
            self.assertEqual(client.get(prefix + '/me').status_code, 401)
            self.assertEqual(client.post(prefix + '/start').status_code, 403)
            self.assertEqual(client.get(prefix + '/poll?state=arbitrary-state').status_code, 403)
            self.assertEqual(client.post(prefix + '/logout').status_code, 401)
            headers = {'Authorization': 'Bearer ' + identity.token}
            self.assertEqual(client.get(prefix + '/me', headers=headers).status_code, 200)
            self.assertEqual(client.post(prefix + '/logout', headers=headers).status_code, 200)
            self.assertEqual(client.get(prefix + '/me', headers=headers).status_code, 401)
            self.assertEqual(actions[-1], ('desktop-authenticated', {'authenticated': False}))


if __name__ == '__main__':
    unittest.main()
