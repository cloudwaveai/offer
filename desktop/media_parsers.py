"""Parse passive platform responses and visible search results without browser scripts."""
from datetime import datetime, timezone
import hashlib
import json
import re
from urllib.parse import urljoin, urlsplit, parse_qs, urlunsplit

from bs4 import BeautifulSoup

from .media_legacy import douyin, weibo


def safe_url(value, base=''):
    url=urljoin(base,str(value or ''))
    try:
        parsed=urlsplit(url)
        return url if parsed.scheme in ('https','http') and parsed.hostname and not parsed.username and not parsed.password else ''
    except ValueError:
        return ''


def published(value):
    if not value:
        return None
    if isinstance(value,(int,float)) or (isinstance(value,str) and value.isdigit()):
        try:
            stamp=float(value)
            if stamp>1e12: stamp/=1000
            return datetime.fromtimestamp(stamp,timezone.utc).isoformat()
        except (ValueError,OverflowError,OSError):
            return None
    try:
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).isoformat()
    except ValueError:
        return None


def toutiao_destination(value):
    """Unwrap only the search page's own redirect links; never request their targets."""
    url=safe_url(value,'https://so.toutiao.com/')
    for _ in range(4):
        parsed=urlsplit(url)
        if parsed.hostname not in ('sou.toutiao.com','so.toutiao.com') or parsed.path.rstrip('/')!='/search/jump': break
        values=parse_qs(parsed.query).get('url',[])
        if len(values)!=1: return ''
        url=safe_url(values[0])
        if not url: return ''
    parsed=urlsplit(url)
    if parsed.hostname in ('sou.toutiao.com','so.toutiao.com') and parsed.path.rstrip('/')=='/search/jump': return ''
    if parsed.scheme=='http' and parsed.hostname in ('toutiao.com','www.toutiao.com','m.toutiao.com','so.toutiao.com','sou.toutiao.com'):
        url=urlunsplit(('https',parsed.netloc,parsed.path,parsed.query,parsed.fragment))
    return url


def parse_response(platform,payload):
    if not isinstance(payload,dict):
        return []
    if platform=='weibo':
        return [p.to_dict() for p in weibo._extract_posts(payload)]
    if platform=='douyin':
        return [p.to_dict() for p in douyin._extract_from_payloads([payload])]
    if platform!='toutiao':
        return []
    rows=[]
    data=payload.get('data') or []
    if isinstance(data,dict): data=data.get('data') or data.get('items') or []
    for item in data if isinstance(data,list) else []:
        if not isinstance(item,dict): continue
        if isinstance(item.get('data'),str):
            try: item={**item,**json.loads(item['data'])}
            except (ValueError,TypeError): pass
        if item.get('is_ad') or item.get('ad_label') or item.get('ad_id'): continue
        title=BeautifulSoup(str(item.get('title') or ''),'html.parser').get_text(' ',strip=True)
        body=BeautifulSoup(str(item.get('abstract') or item.get('description') or ''),'html.parser').get_text(' ',strip=True)
        pid=str(item.get('group_id') or item.get('item_id') or item.get('id') or '')
        url=safe_url(item.get('article_url') or item.get('share_url') or item.get('display_url') or item.get('open_url'),'https://www.toutiao.com/')
        if not url and pid.isdigit(): url=f'https://www.toutiao.com/article/{pid}/'
        if not url or not title: continue
        if not pid: pid=hashlib.sha256(url.encode()).hexdigest()
        rows.append({'platform_id':pid,'title':title,'content':'\n'.join(v for v in [title,body] if v),
                     'content_scope':'search_snippet',
                     'author':str(item.get('source') or item.get('media_name') or ''),'source_url':url,
                     'published_at':published(item.get('publish_time') or item.get('datetime')),
                     'comments':item.get('comment_count',0),'attitudes':item.get('digg_count',0)})
    return rows


def parse_dom(platform,html):
    soup=html if isinstance(html,BeautifulSoup) else BeautifulSoup(html,'html.parser'); rows=[]
    if platform=='douyin':
        seen=set()
        for node in soup.select('[id^="waterfall_item_"]'):
            match=re.fullmatch(r'waterfall_item_(\d{10,25})',node.get('id',''))
            if not match or match[1] in seen or not node.select_one('.search-result-card'): continue
            card=node.select_one('.search-result-card')
            description=card.select_one('[data-e2e="video-desc"],[data-e2e="search-result-desc"],[class*="d1M9CJkV"],[class*="BjLsdJMi"]')
            author=card.select_one('[data-e2e="video-author-name"],[data-e2e="search-card-author-name"],[class*="ZZUGohYq"],[class*="WldPmwm5"]')
            if not description or not author: continue
            content=description.get_text(' ',strip=True)
            if not content: continue
            seen.add(match[1])
            kind=card.select_one('[class*="TtoFOFHo"]')
            is_note=bool(kind and kind.get_text(strip=True)=='图文')
            date=card.select_one('[class*="Dp8LSWfW"],[class*="dO8W7uoF"]')
            rows.append({'platform_id':match[1],'content':content,'author':author.get_text(' ',strip=True),
                         'source_url':f'https://www.douyin.com/{"note" if is_note else "video"}/{match[1]}',
                         'published_at':None,'published_label':date.get_text(' ',strip=True).lstrip('· ').strip() if date else '',
                         'content_scope':'search_card'})
    elif platform=='baidu':
        for node in soup.select('#content_left > .result, #content_left > .c-container'):
            if node.select_one('[data-tuiguang],.ec_tuiguang_container,.ec-tuiguang') or node.has_attr('data-tuiguang'):
                continue
            if any(tag.get_text(strip=True)=='广告' for tag in node.select('.c-color-gray,.ec-tuiguang,.c-gap-left-small')):
                continue
            anchor=node.select_one('h3 a[href]')
            if not anchor: continue
            url=safe_url(node.get('mu') or anchor.get('data-landurl') or anchor['href'],'https://www.baidu.com/')
            if not url: continue
            title=anchor.get_text(' ',strip=True)
            body=node.select_one('.c-abstract,[class*="content-right"],.c-span-last')
            snippet=body.get_text(' ',strip=True) if body else node.get_text(' ',strip=True)
            rows.append({'platform_id':hashlib.sha256(url.encode()).hexdigest(),'title':title,
                         'content':'\n'.join(dict.fromkeys([title,snippet])),'source_url':url,'author':'',
                         'published_at':None})
    elif platform=='toutiao':
        seen=set();seen_ids=set()
        # Result cards are distinct from the hot board and navigation links.
        for card in soup.select('.cs-card'):
            anchor=card.select_one('.cs-header .text-xl a[href]')
            if not anchor: continue
            url=toutiao_destination(anchor['href'])
            if not url or url in seen: continue
            title=anchor.get_text(' ',strip=True)
            if not title: continue
            parsed=urlsplit(url)
            match=re.match(r'^/(?:article/|group/|w/|a)(\d+)(?:/|$)',parsed.path)
            pid=match[1] if match and parsed.hostname in ('toutiao.com','www.toutiao.com','m.toutiao.com') else hashlib.sha256(url.encode()).hexdigest()
            if pid in seen_ids: continue
            seen.add(url);seen_ids.add(pid)
            labels=[n.get_text(' ',strip=True) for n in card.select('span.text-ellipsis') if n.get_text(' ',strip=True)]
            author=labels[-2] if len(labels)>1 else (labels[0] if labels else '')
            date=labels[-1] if len(labels)>1 else ''
            summary=card.select_one('.cs-card-content > div:nth-child(2)')
            snippet=summary.get_text(' ',strip=True) if summary else ''
            footer=' '.join(part for part in (author,date) if part)
            if footer and snippet.endswith(footer): snippet=snippet[:-len(footer)].strip()
            rows.append({'platform_id':pid,'title':title,'content':'\n'.join(p for p in (title,snippet) if p),
                         'author':author,'source_url':url,'published_at':None,'published_label':date,
                         'content_scope':'search_snippet','search_link':safe_url(anchor['href'],'https://so.toutiao.com/'),
                         'destination_host':parsed.hostname})
        for anchor in ([] if soup.select_one('.cs-card') else soup.select('a[href]')):
            url=safe_url(anchor['href'],'https://so.toutiao.com/')
            if not url: continue
            parsed=urlsplit(url)
            if (parsed.hostname not in ('toutiao.com','www.toutiao.com','m.toutiao.com','so.toutiao.com') or
                    not re.match(r'^/(article|group|w)/\d+(?:/|$)',parsed.path)):
                continue
            title=anchor.get_text(' ',strip=True)
            if not title or url in seen: continue
            pid=re.search(r'/(?:article|group|w)/(\d+)',url)[1]
            if pid in seen_ids: continue
            seen.add(url);seen_ids.add(pid)
            node=anchor.find_parent(['article']) or anchor.find_parent(attrs={'data-log-extra':True}) or anchor.parent
            summary=node.select_one('[class*="abstract"],[class*="summary"],.desc')
            author=node.select_one('.source,.author,[class*="source-text"]')
            rows.append({'platform_id':pid,
                         'content_scope':'search_snippet',
                         'title':title,'content':title+('\n'+summary.get_text(' ',strip=True) if summary else ''),
                         'author':author.get_text(' ',strip=True) if author else '',
                         'source_url':url,'published_at':None})
    return rows


RISK_COPY=('您的访问行为异常','访问过于频繁','请完成安全验证','账号存在异常',
           '当前设备暂不支持使用','拖动滑块','请验证您是真人','百度安全验证',
           '访问被拒绝','验证码验证后继续访问','请完成下列验证后继续','请完成验证后继续',
           '请完成以下验证','验证码中间页','拖动下方滑块完成拼图')


def page_problem(html,url):
    soup=html if isinstance(html,BeautifulSoup) else BeautifulSoup(html,'html.parser')
    title=soup.title.get_text(' ',strip=True) if soup.title else ''
    if title in ('安全验证','人机验证','验证码中间页','访问验证','安全检测'):
        return 'risk','页面出现验证或访问限制，请在平台页处理后手动解除暂停'
    for n in soup(['script','style','noscript']): n.decompose()
    text=soup.get_text(' ',strip=True)
    if any(word in text for word in RISK_COPY) or any(p in urlsplit(url).path for p in ('/captcha','/verify','/security-check')):
        return 'risk','页面出现验证或访问限制，请在平台页处理后手动解除暂停'
    if urlsplit(url).hostname in ('passport.weibo.com','passport.weibo.cn','login.sina.com.cn'):
        return 'login','页面要求登录，请先在平台页登录后解除暂停'
    parsed=urlsplit(url)
    if parsed.hostname == 'www.douyin.com' and any(
        '登录后即可搜索' in panel.get_text(' ', strip=True)
        for panel in soup.select('.douyin_login_new_class, [role="dialog"]')
    ):
        return 'login', '抖音搜索页要求登录，采集已停止'
    if (parsed.hostname in ('so.toutiao.com','sou.toutiao.com') and parsed.path=='/search' and
            '登录后内容更精彩' in text and
            '退出登录' not in text and
            not any(value in text for value in ('没有找到相关','未找到相关','暂无搜索结果','抱歉，没有找到')) and
            not parse_dom('toutiao',soup)):
        return 'login','头条搜索页仅返回登录提示，已保留结果并停止；请在平台页检查登录后手动继续'
    return '', ''
