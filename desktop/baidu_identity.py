"""Search-result identities without HTTP requests."""
import re
from urllib.parse import urlsplit, urlunsplit, parse_qs, unquote

VERSION = 1
_UNRESERVED = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~')


def canonical_url(value):
    if not isinstance(value,str) or len(value)>8192 or re.search(r'[\x00-\x20\x7f\\]',value):
        raise ValueError('原文地址无效')
    parsed=urlsplit(value)
    if parsed.scheme.lower() not in ('https','http') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('原文地址无效')
    host=parsed.hostname.encode('idna').decode('ascii').lower()
    if not re.fullmatch(r'[a-z0-9.:-]+',host):raise ValueError('原文地址无效')
    port=parsed.port
    if ':' in host:host='['+host+']'
    if port and (parsed.scheme.lower(),port) not in (('https',443),('http',80)):host+=':'+str(port)
    def percent(match):
        character=chr(int(match.group()[1:],16))
        return character if character in _UNRESERVED else match.group().upper()
    path=re.sub(r'%[0-9a-fA-F]{2}',percent,parsed.path or '/')
    pairs=parsed.query.split('&') if parsed.query else []
    names=[unquote(pair.split('=',1)[0]).lower() for pair in pairs]
    signed=any(name in ('sig','signature','sign','token','x-amz-signature') for name in names)
    query=parsed.query if signed else '&'.join(pair for pair,name in zip(pairs,names) if not name.startswith('utm_'))
    return urlunsplit((parsed.scheme.lower(),host,path,query,parsed.fragment))


def is_redirect(value):
    url=urlsplit(value)
    return url.hostname in ('www.baidu.com','baidu.com') and url.path=='/link' and bool(parse_qs(url.query).get('url'))


def _article(url):
    values=parse_qs(url.query)
    def single(key,pattern=r'[0-9]+'):
        found=values.get(key,[])
        return found[0] if len(found)==1 and re.fullmatch(pattern,found[0]) else None
    if url.hostname=='baijiahao.baidu.com' and url.path=='/s' and (key:=single('id')):
        return 'baijiahao:'+key
    if url.hostname in ('www.toutiao.com','m.toutiao.com','toutiao.com'):
        found=re.fullmatch(r'/(?:article/|i)([0-9]+)/?',url.path)
        if found:return 'toutiao:article:'+found[1]
    if url.hostname in ('www.zhihu.com','zhihu.com'):
        found=re.fullmatch(r'/(?:question/[0-9]+/)?answer/([0-9]+)/?',url.path)
        if found:return 'zhihu:answer:'+found[1]
    if url.hostname=='zhuanlan.zhihu.com' and (found:=re.fullmatch(r'/p/([0-9]+)/?',url.path)):
        return 'zhihu:article:'+found[1]
    if url.hostname=='mp.weixin.qq.com':
        if url.path=='/s':
            biz=single('__biz',r'[A-Za-z0-9+/=]+');mid=single('mid');idx=single('idx')
            if biz and mid and idx:return 'weixin:'+biz+':'+mid+':'+idx
        found=re.fullmatch(r'/s/([A-Za-z0-9_-]+)',url.path)
        if found:return 'weixin:short:'+found[1]
    return None


def identity(value):
    url=canonical_url(value)
    article=_article(urlsplit(url))
    return {'key':('article:'+article) if article else 'url:'+url,
            'kind':'article' if article else 'redirect' if is_redirect(url) else 'url','canonical_url':url}


def evidence(record):
    primary=identity(record['source_url'])
    aliases=[record['source_url']]
    values=record.get('url_aliases')
    for value in (values[:12] if isinstance(values,list) else []):
        try:
            candidate=identity(value)
            if candidate['key']==primary['key'] or is_redirect(value):aliases.append(value)
        except (ValueError,TypeError,UnicodeError):continue
    return {**primary,'aliases':list(dict.fromkeys(aliases)),'version':VERSION}
