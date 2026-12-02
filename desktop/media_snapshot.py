"""Read the currently loaded search page through the owned channel, without navigation."""
from crawler.electron_transport import ElectronConnection, browser_info
from .media_collector import search_page_matches
from .media_parsers import page_problem, parse_dom
from .media_store import MediaStore


async def save_visible_task(task_id, store=None, connection_factory=ElectronConnection, info_reader=browser_info):
    store=store or MediaStore()
    source=store.get_task(task_id)
    if not source or source['platform']!='douyin' or source['status']!='risk' or source['message']!='搜索响应无法读取，请查看平台页':
        raise ValueError('原任务不是抖音搜索响应读取异常')
    before=await info_reader('douyin')
    if not search_page_matches('douyin',before['url'],source['keyword']):
        raise ValueError('当前页面与原任务关键词不一致')
    async with connection_factory('douyin') as connection:
        root=await connection.command('DOM.getDocument',{'depth':0})
        result=await connection.command('DOM.getOuterHTML',{'nodeId':root['root']['nodeId']})
        after=await info_reader('douyin')
        if after['url']!=before['url']:
            raise ValueError('读取期间页面发生变化，未保存')
        html=result.get('outerHTML','')
        problem,message=page_problem(html,after['url'])
        if problem: raise ValueError(message)
        records=parse_dom('douyin',html)
    return store.save_visible_snapshot(task_id,records)
