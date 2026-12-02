"""Operate the visible search form without enabling Network or reading result cards."""
import asyncio

from crawler.electron_transport import ElectronConnection, browser_info
from .media_collector import submit_douyin_search, MediaRisk, MediaTransport
from .platforms import platform_url_allowed


class SearchForm:
    def __init__(self, connection):
        self.connection = connection
        self.url = connection.initial_url

    async def _session_cmd(self, method, args):
        return await self.connection.command(method, args)

    async def search_form(self):
        state = await self.connection.command('Offer.douyinSearchForm', {})
        if state.get('login_required'):
            raise MediaRisk('抖音搜索页要求登录')
        return state

    async def real_click(self, x, y, click_count=1):
        for kind in ('mousePressed', 'mouseReleased'):
            await self.connection.command('Input.dispatchMouseEvent', {
                'type': kind, 'x': x, 'y': y, 'button': 'left', 'clickCount': click_count,
            })

    async def check(self):
        self.url = (await browser_info('douyin'))['url']
        if self.url not in ('', 'about:blank') and not platform_url_allowed('douyin', self.url):
            raise MediaTransport('页面已离开抖音')

    async def pause(self, seconds):
        await asyncio.sleep(seconds)
        await self.check()


async def search_douyin_page(keyword):
    async with ElectronConnection('douyin', search_only=True) as connection:
        form = SearchForm(connection)
        await submit_douyin_search(form, keyword, form.pause, form.check,
                                   inspect_page=form.search_form, resubmit=True)
        return form.url
