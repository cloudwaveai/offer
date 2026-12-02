import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jd_local_session


class CdpErrorsTest(unittest.IsolatedAsyncioTestCase):
    async def timeout_case(self, method, expected_timeout):
        session = jd_local_session.Session()
        session.ws = AsyncMock()
        observed = []
        async def deadline(future, timeout):
            observed.append(timeout)
            future.cancel()
            raise TimeoutError()
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(jd_local_session, 'OUT', Path(directory)), \
                    patch.object(jd_local_session.asyncio, 'wait_for', side_effect=deadline):
                with self.assertRaises(jd_local_session.CdpCommandTimeout) as caught:
                    await session.send(method, {'sensitive': 'must-not-be-logged'})
            log = (Path(directory) / 'cdp-diagnostics.jsonl').read_text(encoding='utf-8')
        self.assertEqual(caught.exception.method, method)
        self.assertEqual(observed, [expected_timeout])
        self.assertEqual(session.pending, {})
        self.assertEqual(session.ws.send.await_count, 1)
        self.assertNotIn('must-not-be-logged', log)
        self.assertEqual(json.loads(log)['method'], method)

    async def test_read_has_longer_deadline_and_records_command(self):
        await self.timeout_case('DOM.getOuterHTML', 20)

    async def test_input_does_not_get_replayed(self):
        await self.timeout_case('Input.dispatchMouseEvent', 8)

    async def test_connection_closure_wakes_pending_command(self):
        session = jd_local_session.Session()
        pending = asyncio.get_running_loop().create_future()
        session.pending[1] = pending
        session.fail_pending('CDP connection closed')
        with self.assertRaisesRegex(RuntimeError, 'CDP connection closed'):
            await pending


if __name__ == '__main__':
    unittest.main()
