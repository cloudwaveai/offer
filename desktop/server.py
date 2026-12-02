"""软件内的本地后端与管理页面，只监听回环地址。"""
import hmac
import json
import os
from pathlib import Path
import sys
import threading
import httpx

from . import state
from .control import dispatch_action


def asset_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "frontend"
    return Path(__file__).resolve().parents[1] / "frontend" / "dist"


def create_application(oa_identity=None,auth_dispatch=None,platform_dispatch=None):
    from fastapi import Depends, Header, HTTPException, Request
    from pydantic import BaseModel, ConfigDict
    from app.main import app, current_user
    from app import auth
    from app.config import settings
    from .media_api import create_router
    from .frontend_assets import frontend_response
    from .platform_api import status_reader, create_router as create_platform_router
    read_platforms = status_reader(platform_dispatch or dispatch_action)
    app.include_router(create_platform_router(current_user, read_platforms))
    app.include_router(create_router(current_user, dispatch=dispatch_action, status_provider=read_platforms))
    from .oa_auth import OAIdentity, create_router as create_auth_router
    from .oa_session import OASession
    from .local_identity import LocalIdentity
    mode = os.environ.get("OFFER_AUTH_MODE", "local")
    if mode not in ("local", "oa"):
        raise ValueError("OFFER_AUTH_MODE must be local or oa")
    identity = oa_identity if oa_identity is not None else (LocalIdentity() if mode == "local" else OAIdentity())
    local_mode = isinstance(identity, LocalIdentity)
    notify_auth=auth_dispatch or dispatch_action
    oa_session=OASession(state.data_root()/('local-session.json' if local_mode else 'oa-session.json'))
    if local_mode:
        oa_session.save(identity.token)
    from .cli.access import LocalAIAccess
    from .cli.access_api import create_router as create_access_router
    runtime = state.read_json(state.data_root() / "runtime.json")
    runtime["auth_session_file"] = "local-session.json" if local_mode else "oa-session.json"
    state.write_json(state.data_root() / "runtime.json", runtime)
    ai_access = LocalAIAccess(state.data_root(), runtime['server_port'], identity, oa_session)
    app.include_router(create_access_router(current_user, ai_access, identity))
    from .prompt_api import create_router as create_prompt_router
    app.include_router(create_prompt_router(current_user))
    app.include_router(create_auth_router(identity,notify_auth,oa_session,on_session=ai_access.session_changed))
    app.router.add_event_handler('shutdown', ai_access.close)

    def desktop_member(authorization: str = Header(default='')):
        try:
            user=identity.member(authorization.removeprefix('Bearer ').strip())
            return user['display_name'] or str(user['id'])
        except HTTPException as error:
            failed_token = authorization.removeprefix('Bearer ').strip()
            if error.status_code in (401,403) and oa_session.invalidate(failed_token):
                ai_access.revoke()
                try:notify_auth('desktop-authenticated',{'authenticated':False})
                except (KeyError,httpx.HTTPError):pass  # Access remains denied if the host has already stopped.
            raise

    app.dependency_overrides[current_user]=desktop_member

    runtime = state.read_json(state.data_root() / "runtime.json")
    bootstrap_used = False
    bootstrap_lock = threading.Lock()
    from .model_settings import ModelSettings, CONFIG_LOCK, AI_FIELDS, sync_legacy
    from .model_api import create_router as create_model_router
    model_store = ModelSettings(state.data_root()/'settings.json')
    model_store.ensure()
    settings_lock = CONFIG_LOCK

    def refresh_model_settings():
        with settings_lock:
            config = state.load_settings()
            for field in AI_FIELDS:
                if field in config: setattr(settings,field,config[field])

    app.include_router(create_model_router(current_user,model_store,refresh_model_settings))

    @app.on_event("startup")
    def migrate_desktop_nodes():
        # 升级前显式派给合并节点的待办，按原任务类型迁移，保留任务内容。
        from datetime import datetime
        from app.database import SessionLocal
        from app.models import CollectTask, CollectNode
        with SessionLocal() as database:
            for mode, role in (("search", "recruit"), ("company", "company")):
                database.query(CollectTask).filter(
                    CollectTask.status == "pending",
                    CollectTask.mode == mode).update({"target_node": state.worker_node_id(role)})
            database.query(CollectNode).filter(CollectNode.node_id == "desktop").update(
                {"last_seen": datetime(2000, 1, 1)})
            database.commit()

    class ServiceSettings(BaseModel):
        model_config = ConfigDict(extra="forbid")
        values: dict[str, str]

    @app.post("/api/desktop/session")
    def bootstrap(x_desktop_token: str = Header(default="")):
        nonlocal bootstrap_used
        with bootstrap_lock:
            if bootstrap_used or not hmac.compare_digest(x_desktop_token, runtime["bootstrap_token"]):
                raise HTTPException(401, "桌面会话无效")
            bootstrap_used = True
        # The single-use host bootstrap is required before exposing either session.
        token=oa_session.load()
        if token:
            try:identity.member(token)
            except HTTPException as error:
                if error.status_code in (401,403):oa_session.clear()
                token=''
        return {"token": token, "requires_oa": not local_mode}

    @app.get("/api/desktop/settings")
    def get_settings(user=Depends(current_user)):
        from .service_settings import display_values
        config = state.load_settings()
        return {"values": display_values(config, state.SERVICE_FIELDS, state.SECRET_FIELDS),
                "configured": {field: bool(config.get(field)) for field in state.SECRET_FIELDS},
                "data_directory": str(state.data_root())}

    def update_service_settings(body):
        from .service_settings import update_values
        try:
            config = update_values(state.initialize(), body.values, state.SERVICE_FIELDS, state.SECRET_FIELDS)
            if AI_FIELDS.intersection(body.values): config = sync_legacy(config)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        state.write_json(state.data_root() / "settings.json", config)
        for field in (*state.SERVICE_FIELDS, "ai_openai_transport"):
            if hasattr(settings, field) and field in config:
                setattr(settings, field, config[field])
        settings.ai_openai_transport = config.get("ai_openai_transport", "")
        from app import feishu
        feishu._token_cache.update(token="", expire_at=0.0)
        return {"success": True}

    @app.post("/api/desktop/settings")
    def save_settings(body: ServiceSettings, user=Depends(current_user)):
        with settings_lock:
            return update_service_settings(body)

    @app.post("/api/desktop/action/{action}")
    def action(action: str, user=Depends(current_user)):
        from .platforms import PLATFORMS
        if action not in ('open-data', *(f'login-{role}' for role in PLATFORMS)):
            raise HTTPException(400, "未知操作")
        try:
            dispatch_action(action)
        except (KeyError, ValueError, httpx.HTTPError) as error:
            raise HTTPException(503, "桌面宿主未响应，请重试") from error
        return {"success": True}

    root = asset_root().resolve()
    if not getattr(sys, 'frozen', False):
        from .frontend_bundle import snapshot_frontend
        root = snapshot_frontend(root, state.data_root() / 'ui-bundles')

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str, request: Request):
        return frontend_response(root, path, request)

    return app


def run_server():
    import uvicorn
    from .media_store import MediaStore
    from .opinion.runner import OpinionRunner
    runtime = state.read_json(state.data_root() / "runtime.json")
    application=create_application()
    runner=OpinionRunner(MediaStore())
    application.router.add_event_handler('startup',runner.start)
    application.router.add_event_handler('shutdown',runner.stop)
    uvicorn.run(application, host="127.0.0.1", port=runtime["server_port"],
                log_config=None, access_log=False)
