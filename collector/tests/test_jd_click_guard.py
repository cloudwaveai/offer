from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import jd_local_session


class ClickGuardTest(unittest.IsolatedAsyncioTestCase):
    def session(self, html):
        session = jd_local_session.Session()
        soup = BeautifulSoup(html, 'html.parser')
        session.document = AsyncMock(return_value=(1, html, soup, soup.get_text()))
        async def send(method, params=None, **kwargs):
            if method == 'DOM.querySelectorAll': return {'nodeIds': [2]}
            if method == 'DOM.getBoxModel': return {'model': {'content': [100,200,300,200,300,250,100,250]}}
            if method == 'Page.getLayoutMetrics': return {'cssVisualViewport': {'clientWidth': 1000, 'clientHeight': 800}}
            return {}
        session.send = AsyncMock(side_effect=send)
        return session

    async def test_communication_word_in_job_title_does_not_block_reading(self):
        session = self.session('<div class="card-area"><div class="job-info">'
            '<a class="job-name" href="/job_detail/abc.html">客服沟通专员</a></div></div>')
        with tempfile.TemporaryDirectory() as d, patch.object(jd_local_session, 'OUT', Path(d)):
            result = await session.operate({'op': 'click', 'selector': '.card-area:nth-of-type(1) .job-info'})
        self.assertTrue(result['ok'])

    async def test_action_button_stays_blocked(self):
        session = self.session('<button class="btn-search">立即沟通</button>')
        with tempfile.TemporaryDirectory() as d, patch.object(jd_local_session, 'OUT', Path(d)):
            with self.assertRaisesRegex(RuntimeError, 'Account/business'):
                await session.operate({'op': 'click', 'selector': 'button.btn-search'})
        self.assertFalse(any(c.args[0] == 'Input.dispatchMouseEvent' for c in session.send.call_args_list))

    async def test_identity_bound_selector_only_clicks_job_region(self):
        session = self.session('<div class="card-area"><div class="job-info">'
            '<a class="job-name" href="/job_detail/abc.html">沟通专员</a></div></div>')
        with tempfile.TemporaryDirectory() as d, patch.object(jd_local_session, 'OUT', Path(d)):
            result = await session.operate({'op': 'click', 'selector':
                '.card-area:has(a.job-name[href="/job_detail/abc.html"]) .job-info'})
        self.assertTrue(result['ok'])

    async def test_job_region_containing_action_button_is_not_exempt(self):
        session = self.session('<div class="card-area"><div class="job-info">'
            '<a class="job-name" href="/job_detail/abc.html">岗位</a><button>立即沟通</button></div></div>')
        with tempfile.TemporaryDirectory() as d, patch.object(jd_local_session, 'OUT', Path(d)):
            with self.assertRaisesRegex(RuntimeError, 'Account/business'):
                await session.operate({'op': 'click', 'selector': '.card-area:nth-of-type(1) .job-info'})

    async def test_eight_second_review_interval_accepts_next_card_after_nine_seconds(self):
        session = self.session('<div class="card-area"><div class="job-info">'
            '<a class="job-name" href="/job_detail/abc.html">投放</a></div></div>')
        session.min_action_interval = 8
        session.last_action = time.monotonic() - 9
        with tempfile.TemporaryDirectory() as d, patch.object(jd_local_session, 'OUT', Path(d)):
            result = await session.operate({'op': 'click', 'selector': '.card-area:nth-of-type(1) .job-info'})
        self.assertTrue(result['ok'])

    async def test_default_manual_session_still_enforces_twelve_seconds(self):
        session = self.session('<input class="input"/>')
        session.last_action = time.monotonic() - 9
        with tempfile.TemporaryDirectory() as d, patch.object(jd_local_session, 'OUT', Path(d)):
            with self.assertRaisesRegex(RuntimeError, 'Minimum 12-second'):
                await session.operate({'op': 'click', 'selector': 'input.input'})


if __name__ == '__main__': unittest.main()
