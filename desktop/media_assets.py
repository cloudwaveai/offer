"""Passive local image association and authenticated, content-addressed reads."""
import hashlib
import json
import logging
import re
from pathlib import Path
from fastapi import HTTPException
from fastapi.responses import Response
from . import state

log = logging.getLogger(__name__)
ASSET = re.compile(r'^[0-9a-f]{64}\.(png|jpg|gif|webp|avif)$')
MIMES = {'png':'image/png', 'jpg':'image/jpeg', 'gif':'image/gif', 'webp':'image/webp', 'avif':'image/avif'}
SAVED_FIELDS=('asset_id','mime','byte_length','status','capture_mode','received_url')


async def archive_media(records, command, *, allow_capture=lambda:True):
    for row in records:
        if not allow_capture():break
        media = row.get('media') or []
        if not media: continue
        urls = list(dict.fromkeys(url for item in media if item.get('status') != 'saved' for url in item.get('urls', [])))
        received = {};channel_available=True
        try:
            # The authenticated host channel bounds each command to 8 KiB.
            chunks, chunk = [], []
            for url in urls:
                if chunk and (len(chunk) >= 24 or len(json.dumps({'urls':chunk+[url]},ensure_ascii=False).encode()) > 6000):
                    chunks.append(chunk); chunk = []
                chunk.append(url)
            if chunk: chunks.append(chunk)
            for chunk in chunks:
                if not allow_capture():break
                result = await command({'urls': chunk})
                received.update({item['url']:item for item in result.get('items', [])})
        except Exception:
            channel_available=False
            log.warning('Passive image read unavailable; post text retained')
        saved = []
        for item in media:
            if item.get('status') == 'saved':
                saved.append(item); continue
            candidates = [received[url] for url in item.get('urls', []) if url in received]
            match = next((value for value in candidates if value.get('status') == 'saved' and ASSET.fullmatch(value.get('asset_id',''))), None)
            saved.append({**item, **({**{key:match[key] for key in SAVED_FIELDS if key in match},'reason':''}
                                    if match else {'status':candidates[0].get('status','not_received') if candidates else 'not_received',
                                                  'reason':candidates[0].get('reason','not_observed') if candidates else 'not_observed'})})
            if allow_capture() and channel_available and not match and item.get('kind') in ('image','video_preview') and row.get('platform_id'):
                try:
                    result = await command({'urls':item.get('urls', [])[:4],
                        'video_post_id' if item['kind']=='video_preview' else 'image_post_id':str(row['platform_id'])})
                    preview = result.get('preview') or {}
                    if preview.get('status') == 'saved' and ASSET.fullmatch(preview.get('asset_id','')):
                        saved[-1].update({**{key:preview[key] for key in SAVED_FIELDS if key in preview},'reason':''})
                    elif preview.get('reason') and saved[-1]['reason']=='not_observed':saved[-1]['reason']=preview['reason']
                except Exception: log.warning('Visible image preview unavailable; post retained')
        row['media'] = saved
    return records


def merge_saved_media(prior, current):
    if 'media' not in current:
        if prior.get('media'): current['media'] = prior['media']
        return
    for item in current['media']:
        if item.get('status') == 'saved': continue
        for old in prior.get('media') or []:
            same_urls = set(item.get('urls', [])) & set(old.get('urls', []))
            same_preview = item.get('kind') == 'video_preview' and old.get('kind') == 'video_preview'
            if old.get('status') == 'saved' and old.get('kind') == item.get('kind') and (same_urls or same_preview):
                item.update({**{key:old[key] for key in SAVED_FIELDS if key in old},'reason':''})
                break


def asset_response(post, asset_id, directory=None):
    if not ASSET.fullmatch(asset_id): raise HTTPException(404, '图片不存在')
    media = (post.get('data') or {}).get('media') or []
    if not any(item.get('asset_id') == asset_id and item.get('status') == 'saved' for item in media):
        raise HTTPException(404, '该帖子没有此图片')
    root = Path(directory) if directory is not None else state.data_root() / 'media-assets'
    target = root / asset_id
    try:
        if target.is_symlink() or not target.is_file() or target.stat().st_size > 5*1024*1024: raise ValueError()
        content = target.read_bytes()
        if hashlib.sha256(content).hexdigest() != asset_id.split('.')[0]: raise ValueError()
    except (OSError, ValueError): raise HTTPException(404, '本地图片不可用') from None
    return Response(content, media_type=MIMES[asset_id.rsplit('.',1)[1]], headers={
        'X-Content-Type-Options':'nosniff', 'Cache-Control':'private, no-store',
        'Content-Security-Policy':"default-src 'none'; sandbox"})
