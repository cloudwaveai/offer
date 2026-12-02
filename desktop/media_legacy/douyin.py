"""Migrated field parser from news/shared/crawler/douyin.py; browser and HTTP execution are excluded."""

import logging
import re
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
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
    collect_count: int = 0
    ip_location: str = ''
    sec_uid: str = ''
    unique_id: str = ''
    short_id: str = ''
    signature: str = ''
    avatar: str = ''
    cover_url: str = ''
    aweme_type: str = ''
    video_download_url: str = ''
    music_download_url: str = ''
    image_urls: str = ''

    def to_dict(self) -> dict:
        d = asdict(self)
        d['published_at'] = self.published_at.isoformat() if self.published_at else None
        return d

def _clean(text: str) -> str:
    text = re.sub('<[^>]+>', '', text or '')
    return text.strip()

def _first_url(d: dict, key: str) -> str:
    """从 {key: {url_list: [...]}} 结构取第一个 url，兜底空串。"""
    obj = d.get(key) or {}
    urls = obj.get('url_list') or []
    return urls[0] if urls else ''

def _extract_cover(video: dict) -> str:
    """封面：优先 raw_cover，再 origin_cover，取 url_list（无水印那个）。"""
    obj = video.get('raw_cover') or video.get('origin_cover') or {}
    urls = obj.get('url_list') or []
    if not urls:
        return ''
    return urls[1] if len(urls) > 1 else urls[0]

def _extract_video_url(video: dict) -> str:
    """视频地址：h264 优先，其次 256，再次默认 play_addr。"""
    for key in ('play_addr_h264', 'play_addr_256', 'play_addr'):
        urls = (video.get(key) or {}).get('url_list') or []
        if urls:
            return urls[-1]
    return ''

def _extract_music_url(aweme: dict) -> str:
    """背景音乐地址。"""
    return ((aweme.get('music') or {}).get('play_url') or {}).get('uri', '') or ''

def _extract_images(aweme: dict) -> list[str]:
    """图文笔记的图片地址列表（普通视频为空）。"""
    out = []
    for img in aweme.get('images') or []:
        urls = (img or {}).get('url_list') or []
        if urls:
            out.append(urls[-1])
    return out

def _parse_aweme(aweme: dict) -> RawPost | None:
    """解析一条抖音视频(aweme_info)。字段对照搜索接口真实结构补全。

    注意：传入的应是已解包的 aweme_info（见 _extract_from_payloads），
    不是搜索结果外层的 post_item。
    """
    if not isinstance(aweme, dict):
        return None
    aid = str(aweme.get('aweme_id') or aweme.get('group_id') or '')
    if not aid:
        return None
    author = aweme.get('author') or {}
    stats = aweme.get('statistics') or {}
    video = aweme.get('video') or {}
    create_ts = aweme.get('create_time')
    published = datetime.fromtimestamp(create_ts, timezone.utc) if create_ts else None
    images = _extract_images(aweme)
    src = 'https://www.douyin.com/note/%s' % aid if images else 'https://www.douyin.com/video/%s' % aid
    return RawPost(platform_id=aid, author=_clean(author.get('nickname', '')), author_id=str(author.get('uid') or ''), content=_clean(aweme.get('desc', '')), reposts=int(stats.get('share_count') or 0), comments=int(stats.get('comment_count') or 0), attitudes=int(stats.get('digg_count') or 0), source_url=src, published_at=published, collect_count=int(stats.get('collect_count') or 0), ip_location=aweme.get('ip_label', '') or '', sec_uid=str(author.get('sec_uid') or ''), unique_id=str(author.get('unique_id') or ''), short_id=str(author.get('short_id') or ''), signature=_clean(author.get('signature', '')), avatar=_first_url(author, 'avatar_thumb'), cover_url=_extract_cover(video), aweme_type=str(aweme.get('aweme_type')) if aweme.get('aweme_type') is not None else '', video_download_url=_extract_video_url(video), music_download_url=_extract_music_url(aweme), image_urls=','.join(images))

def _unwrap_aweme_infos(post_item: dict) -> list[dict]:
    """从一条搜索结果 post_item 里取出 aweme_info。

    抖音搜索结果有两种结构：
      - 普通视频：post_item["aweme_info"]
      - 混排/合集：post_item["aweme_mix_info"]["mix_items"] 是一个列表
    之前只取了普通视频，混排结果整批漏掉，导致条数偏少。
    """
    if not isinstance(post_item, dict):
        return []
    info = post_item.get('aweme_info')
    if isinstance(info, dict):
        return [info]
    mix = post_item.get('aweme_mix_info') or {}
    items = mix.get('mix_items') or []
    return [it for it in items if isinstance(it, dict)]

def _extract_from_payloads(payloads: list[dict], stat: dict | None=None) -> list[RawPost]:
    """从拦截到的若干搜索响应 JSON 里抽视频。

    stat（可选）回填解析漏斗计数，定位"结果少"丢在哪一步：
      raw_items     —— 响应 data 列表里的原始条目数
      unwrapped     —— 拆出的 aweme 数（含混排合集展开）
      parsed_ok     —— 成功解析成 RawPost 的数
      deduped_out   —— 因 id 重复被去掉的数
      data_keys     —— 每个响应顶层的 key（看结构对不对）
    """
    posts: list[RawPost] = []
    seen: set[str] = set()
    if stat is not None:
        stat.update({'raw_items': 0, 'unwrapped': 0, 'parsed_ok': 0, 'deduped_out': 0, 'data_keys': []})
    for data in payloads:
        if stat is not None and isinstance(data, dict):
            stat['data_keys'].append(','.join(list(data.keys())[:12]))
        items = data.get('data') or data.get('business_data') or []
        if not isinstance(items, list):
            continue
        if stat is not None:
            stat['raw_items'] += len(items)
        for post_item in items:
            awemes = _unwrap_aweme_infos(post_item)
            if stat is not None:
                stat['unwrapped'] += len(awemes)
            for aweme in awemes:
                p = _parse_aweme(aweme)
                if not p:
                    continue
                if stat is not None:
                    stat['parsed_ok'] += 1
                if p.platform_id not in seen:
                    seen.add(p.platform_id)
                    posts.append(p)
                elif stat is not None:
                    stat['deduped_out'] += 1
    return posts

def _apply_watermark(posts: list[RawPost], since: str | None) -> list[RawPost]:
    """最新排序下按水位线截断：保留 published_at > since 的，遇到首个 <= since 即止。

    published_at 为空的帖子无法判断时序，保守保留、不触发截断。
    """
    if not since:
        return posts
    try:
        since_dt = datetime.fromisoformat(since)
    except ValueError:
        return posts
    fresh: list[RawPost] = []
    for p in posts:
        if p.published_at is not None and p.published_at <= since_dt:
            break
        fresh.append(p)
    return fresh
