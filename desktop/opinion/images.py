"""Read only the saved, content-addressed images belonging to the frozen input."""
import hashlib
from app.ai_client import AIError
from ..media_assets import ASSET

MAX_IMAGE_BYTES=5*1024*1024
MAX_TOTAL_BYTES=32*1024*1024


def image_mime(data):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):return 'image/png'
    if data.startswith(b'\xff\xd8\xff'):return 'image/jpeg'
    if data.startswith((b'GIF87a',b'GIF89a')):return 'image/gif'
    if data.startswith(b'RIFF') and data[8:12]==b'WEBP':return 'image/webp'
    raise ValueError('不支持的图片内容')


def prepare(source,root):
    if not source.get('images'):return source,[],[]
    directory=root/'media-assets';parts=[];sent=[];missing=[];seen=set();total=0
    for image in source['images']:
        asset=image.get('asset_id','')
        if not ASSET.fullmatch(asset):raise AIError('图片标识无效，未发送请求')
        if asset in seen:continue
        seen.add(asset);target=directory/asset
        try:
            if directory.is_symlink() or target.is_symlink():raise ValueError('本地图片不可用')
            with target.open('rb') as file:data=file.read(MAX_IMAGE_BYTES+1)
            if not data or len(data)>MAX_IMAGE_BYTES or hashlib.sha256(data).hexdigest()!=asset.split('.')[0]:
                raise ValueError('本地图片校验失败')
            mime=image_mime(data)
        except (OSError,ValueError):
            missing.append({'asset_id':asset,'reason':'本地图片缺失、损坏或格式不受支持'});continue
        total+=len(data)
        if total>MAX_TOTAL_BYTES:raise AIError('单次判定图片总量超过32MiB，未发送请求')
        sent.append({'asset_id':asset});parts.append({'mime':mime,'data':data})
    actual=source|{'images':sent}
    if missing:actual['unavailable_images']=missing
    return actual,parts,missing
