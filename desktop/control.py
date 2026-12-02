"""后端到 Electron 的有应答命令通道，凭据只在进程环境内传递。"""
import os
import httpx


class MediaCooldownError(RuntimeError):
    def __init__(self,deadline):self.deadline=deadline


def dispatch_action(action, payload=None):
    port = int(os.environ["OFFER_CONTROL_PORT"])
    token = os.environ["OFFER_CONTROL_TOKEN"]
    with httpx.Client(timeout=15 if action=='media-clear' else 5, trust_env=False) as client:
        response = client.post(f"http://127.0.0.1:{port}/action/{action}",
                               headers={"Authorization": "Bearer " + token}, json=payload or {})
        if action=='media-clear' and response.status_code==503:
            payload=response.json()
            deadline=payload.get('retry_after_at')
            if payload.get('code')=='MEDIA_COOLDOWN' and isinstance(deadline,(int,float)):
                raise MediaCooldownError(deadline)
        response.raise_for_status()
        body=response.json()
        return body.get('result') if isinstance(body,dict) else None
