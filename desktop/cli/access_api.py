"""HTTP boundary for app-owned CLI access, separate from OA UI routes."""
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool


class AccessInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    enabled: bool
    task_control: bool = False


def create_router(current_user, access, identity):
    router = APIRouter(prefix='/api/desktop')

    @router.get('/ai-access', dependencies=[Depends(current_user)])
    def status():
        return access.state()

    @router.put('/ai-access', dependencies=[Depends(current_user)])
    def configure(body: AccessInput, authorization: str = Header('')):
        token = authorization.removeprefix('Bearer ').strip()
        user = identity.member(token)
        if not token or token != access.session.load():
            raise HTTPException(403, '请使用软件当前登录身份设置运维 访问')
        return access.configure(body.enabled, body.task_control, user)

    @router.post('/local-cli/execute')
    async def execute(request: Request):
        headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}
        try:
            if (request.client is None or request.client.host != '127.0.0.1' or
                request.headers.get('host') != f'127.0.0.1:{access.port}' or
                any(name in request.headers for name in ('origin', 'referer', 'sec-fetch-site', 'cookie'))):
                raise HTTPException(403, '仅允许本机 CLI 访问')
            credential = request.headers.get('authorization', '').removeprefix('Bearer ')
            if len(credential) != 64: raise HTTPException(401, '运维 凭据无效')
            access.authenticate(credential)
            if request.headers.get('content-type', '').split(';')[0] != 'application/json':
                raise HTTPException(415, '请求必须为 JSON')
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 16384: raise HTTPException(413, '请求超过 16 KiB')
            try:
                value = json.loads(body)
                if not isinstance(value, dict) or set(value) != {'argv'}: raise ValueError()
                argv = value['argv']
                if (not isinstance(argv, list) or not 1 <= len(argv) <= 128 or
                    any(not isinstance(arg, str) or len(arg) > 1024 for arg in argv)): raise ValueError()
            except (ValueError, TypeError):
                raise HTTPException(422, '命令参数无效') from None
            result, code, csv = await run_in_threadpool(access.execute, argv, credential)
            headers['X-Offer-Exit-Code'] = str(code)
            if csv is not None: return Response(csv, media_type='text/csv; charset=utf-8', headers=headers)
            encoded = json.dumps(result, ensure_ascii=False).encode('utf-8')
            if len(encoded) > 8 * 1024 * 1024: raise HTTPException(413, '查询结果超过 8 MiB，请缩小范围')
            return Response(encoded, media_type='application/json', headers=headers)
        except HTTPException as error:
            code = 4 if error.status_code in (401, 403) else 5
            headers['X-Offer-Exit-Code'] = str(code)
            return JSONResponse({'ok': False, 'error': {'code': 'access_rejected', 'message': error.detail}},
                                status_code=error.status_code, headers=headers)
        except Exception:
            headers['X-Offer-Exit-Code'] = '6'
            return JSONResponse({'ok': False, 'error': {'code': 'service_error',
                'message': '运维 服务异常；操作结果可能已提交，请查询任务，不要直接重试。'}}, status_code=503, headers=headers)

    return router
