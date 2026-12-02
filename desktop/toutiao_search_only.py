"""Open a Toutiao web search in its existing Electron session."""
import asyncio
from urllib.parse import urlsplit

from crawler.electron_transport import ElectronConnection
from .media_collector import MediaRisk, MediaTransport, search_page_matches, search_url


async def search_toutiao_page(keyword):
    async with ElectronConnection('toutiao', search_only=True) as page:
        await page.command('Page.navigate', {'url': search_url('toutiao', keyword)})
        for _ in range(32):
            state = await page.command('Offer.toutiaoSearchStatus', {})
            url = state['url']
            parsed = urlsplit(url)
            if not state['loading']:
                if parsed.hostname == 'open.douyin.com' and '/oauth/' in parsed.path:
                    raise MediaRisk('今日头条要求登录授权')
                if parsed.path.rstrip('/') == '/search' and search_page_matches('toutiao', url, keyword):
                    return url
            await asyncio.sleep(.5)
    raise MediaTransport('未能确认今日头条已打开对应关键词的搜索页')
