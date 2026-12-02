"""Native ownership, failure propagation and cleanup without browser connections."""
import asyncio
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'collector')]
from crawler.electron_transport import ElectronConnection, ElectronHostError, ElectronSafetyError, host_request
from company_collect import _Conn


class NativeTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_verification_and_control_failure_have_distinct_protocol_errors(self):
        for code,error_type in [('MEDIA_VERIFICATION',ElectronSafetyError),('MEDIA_SAFETY_STOP',ElectronHostError)]:
            def respond(request):return httpx.Response(503,json={'success':False,'code':code})
            async with httpx.AsyncClient(base_url='http://127.0.0.1:1',transport=httpx.MockTransport(respond)) as client:
                with self.assertRaises(error_type):await host_request(client,'browser-command',{})

    async def test_wrong_owned_page_releases_lease_and_closes_client(self):
        client = AsyncMock()
        request = AsyncMock(side_effect=[{'lease': 'owned', 'target': {'id': 'native:recruit'}},
                                        {'released': True}])
        with patch('crawler.electron_transport.host_client', return_value=client), \
                patch('crawler.electron_transport.host_request', request):
            with self.assertRaises(ElectronHostError):
                await ElectronConnection('company').__aenter__()
        self.assertEqual([call.args[1] for call in request.call_args_list],
                         ['browser-open', 'browser-release'])
        client.aclose.assert_awaited_once()

    async def test_missing_input_acknowledgement_is_never_replayed(self):
        connection = ElectronConnection('company')
        connection.client = AsyncMock()
        connection.lease = 'owned'
        request = AsyncMock(side_effect=httpx.ReadTimeout('uncertain acknowledgement'))
        with patch('crawler.electron_transport.host_request', request):
            with self.assertRaises(ElectronHostError):
                await connection.command('Input.insertText', {'text': '半糖'})
        request.assert_awaited_once()

    async def test_company_failure_wakes_document_wait_and_blocks_more_input(self):
        connection = ElectronConnection('company')
        connection.recv = AsyncMock(return_value='{"method":"Target.targetCrashed","params":{"message":"验证，已停止"}}')
        connection.command = AsyncMock()
        collector = _Conn(connection)
        collector.session_id = 'owned'
        collector._main_done = asyncio.Event()
        await collector._loop()
        self.assertTrue(collector._main_done.is_set())
        with self.assertRaisesRegex(RuntimeError, '验证'):
            await collector.cmd('Input.insertText', {'text': '半糖'})
        connection.command.assert_not_called()


if __name__ == '__main__':
    unittest.main()
