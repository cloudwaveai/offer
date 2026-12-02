"""Serve the local management UI without accessing platform pages."""
import re
from fastapi import HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response

HASHED_ASSET = re.compile(r'^.+-[A-Za-z0-9_-]{8,}\.[A-Za-z0-9]+$')


def frontend_response(root, path, request):
    if path == 'api' or path.startswith('api/'):
        raise HTTPException(404)
    candidate = (root / path).resolve()
    if not candidate.is_relative_to(root):
        raise HTTPException(404)
    if candidate.is_file() and candidate.name != 'index.html':
        hashed = candidate.parent == root / 'assets' and HASHED_ASSET.fullmatch(candidate.name)
        headers = {'Cache-Control': 'public, max-age=31536000, immutable' if hashed else 'no-cache'}
        response = FileResponse(candidate, stat_result=candidate.stat(), headers=headers)
        etags = {value.strip().removeprefix('W/').strip()
                 for value in request.headers.get('if-none-match', '').split(',')}
        if response.headers['etag'] in etags or '*' in etags:
            return Response(status_code=304, headers={key: response.headers[key]
                            for key in ('cache-control', 'etag', 'last-modified')})
        return response
    if candidate.suffix and candidate.name != 'index.html':
        raise HTTPException(404)
    index = root / 'index.html'
    if not index.is_file():
        raise HTTPException(503, '管理界面尚未打包')
    html = index.read_text(encoding='utf-8').replace(
        '<head>', '<head><script>window.__offerDesktop=true;</script>', 1)
    return HTMLResponse(html, headers={'Cache-Control': 'no-store'})
