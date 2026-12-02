"""Migrated field parser from news/shared/crawler/weibo.py; browser and HTTP execution are excluded."""

import logging
import re
from html import unescape
from dataclasses import dataclass, asdict, field
from datetime import datetime
from urllib.parse import urlsplit
logger=logging.getLogger(__name__)

@dataclass
class RawPost:
    platform_id: str
    author: str
    author_id: str
    content: str
    reposts: int
    comments: int
    attitudes: int
    source_url: str
    published_at: datetime | None
    content_scope: str = 'post_text'
    media: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d['published_at'] = self.published_at.isoformat() if self.published_at else None
        return d

def _clean_html(text: str) -> str:
    """去除微博正文里的 HTML 标签，保留文字。"""
    text = re.sub('<br\\s*/?>', '\n', text)
    text = re.sub('<[^>]+>', '', text)
    return unescape(text).strip()

def _parse_time(s: str) -> datetime | None:
    """微博时间格式多变，尽量解析，失败返回 None。"""
    if not s:
        return None
    try:
        return datetime.strptime(s, '%a %b %d %H:%M:%S %z %Y')
    except ValueError:
        return None

def _extract_posts(payload: dict, stat: dict | None=None) -> list[RawPost]:
    """从搜索响应里抽取微博帖子。

    微博实时搜索(type=61)返回的 cards 常多层嵌套：帖子可能直接在 card.mblog，
    也可能裹在 card.card_group 里，而 card_group 的子项还可能再裹一层。旧版只展开
    一层会漏取，这里改递归遍历，无论裹几层都能取到 mblog。

    stat（可选）回填诊断：total_cards(顶层卡片数)、card_types(各类型计数)、
    with_mblog(带帖子的卡片数)、parsed_ok(成功解析数)，定位“卡片多却提取少”。
    """
    posts: list[RawPost] = []
    seen: set[str] = set()
    cards = (payload.get('data') or {}).get('cards') or []
    if stat is not None:
        stat.update({'total_cards': len(cards), 'card_types': {}, 'with_mblog': 0, 'parsed_ok': 0, 'deduped_out': 0})
    _walk_cards(cards, posts, seen, stat, top=True)
    return posts

def _walk_cards(cards: list, posts: list, seen: set, stat: dict | None, top: bool=False) -> None:
    """递归遍历卡片树，凡带 mblog 即解析；card_group 继续下钻。"""
    for card in cards or []:
        if not isinstance(card, dict):
            continue
        if stat is not None and top:
            ct = str(card.get('card_type', '?'))
            stat['card_types'][ct] = stat['card_types'].get(ct, 0) + 1
        mblog = card.get('mblog')
        if mblog:
            if stat is not None:
                stat['with_mblog'] += 1
            try:
                p = _parse_mblog(mblog)
                if p.platform_id and p.platform_id not in seen:
                    seen.add(p.platform_id)
                    posts.append(p)
                    if stat is not None:
                        stat['parsed_ok'] += 1
                elif stat is not None:
                    stat['deduped_out'] += 1
            except Exception as e:
                logger.warning('parse mblog failed: %s', e)
        group = card.get('card_group')
        if group:
            _walk_cards(group, posts, seen, stat)

def _media_urls(*values):
    urls = []
    for value in values:
        if isinstance(value, dict): value = value.get('url')
        if not isinstance(value, str) or len(value) > 1024: continue
        try:
            parsed = urlsplit(value)
            if (parsed.scheme == 'https' and parsed.hostname and not parsed.username and not parsed.password and
                not parsed.port and any(parsed.hostname == host or parsed.hostname.endswith('.'+host) for host in ('sinaimg.cn', 'sinaimg.com')) and value not in urls):
                urls.append(value)
        except ValueError: continue
    return urls


def _media(mblog):
    media = []
    pictures = mblog.get('pics') or []
    for pic in pictures[:18] if isinstance(pictures, list) else []:
        if not isinstance(pic, dict): continue
        urls = _media_urls(pic.get('url'), pic.get('large'), pic.get('original'))
        if urls: media.append({'kind': 'image', 'order': len(media), 'urls': urls})
    page = mblog.get('page_info') or {}
    if isinstance(page, dict) and page.get('type') == 'video':
        media.append({'kind': 'video_preview', 'order': len(media), 'urls': _media_urls(page.get('page_pic'))})
    return media


def _parse_mblog(mblog: dict) -> RawPost:
    user = mblog.get('user') or {}
    pid = str(mblog.get('id') or mblog.get('mid') or '')
    long_text = mblog.get('longText') or {}
    full = long_text.get('longTextContent') if isinstance(long_text, dict) else None
    full = full or mblog.get('longTextContent')
    full = full if isinstance(full, str) and full.strip() else ''
    is_long = mblog.get('isLongText') in (True, 1, '1', 'true')
    scope = 'full_post' if full else ('search_excerpt' if is_long else 'post_text')
    return RawPost(platform_id=pid, author=user.get('screen_name', ''), author_id=str(user.get('id', '')), content=_clean_html(full or mblog.get('text', '')), reposts=int(mblog.get('reposts_count') or 0), comments=int(mblog.get('comments_count') or 0), attitudes=int(mblog.get('attitudes_count') or 0), source_url=f'https://m.weibo.cn/detail/{pid}', published_at=_parse_time(mblog.get('created_at', '')), content_scope=scope, media=_media(mblog))

def _parse_since(since: str | None) -> datetime | None:
    """把 ISO 水位线字符串解析成 datetime，失败/空返回 None。"""
    if not since:
        return None
    try:
        return datetime.fromisoformat(since)
    except ValueError:
        return None

def _take_until_watermark(posts: list[RawPost], since_dt: datetime) -> tuple[list[RawPost], bool]:
    """返回(早于等于水位线之前的新帖, 是否已触达水位线)。

    published_at 为空的帖子无法判断时序，保守保留、不触发停翻。
    """
    fresh: list[RawPost] = []
    for p in posts:
        if p.published_at is not None and p.published_at <= since_dt:
            return (fresh, True)
        fresh.append(p)
    return (fresh, False)
