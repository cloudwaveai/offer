"""Application-owned local AI command access."""
from collections import deque
import hmac
import json
from pathlib import Path
import secrets
import threading
import time

from fastapi import HTTPException

from desktop import state
from .client import CLIError, LocalClient, check_response
from .commands import request_for
from .credential import protect
from .parser import build_parser, capabilities


class LocalAIAccess:
    def __init__(self, root, port, identity, session, *, client_factory=None, clock=time.monotonic):
        self.root, self.port, self.identity, self.session = Path(root), port, identity, session
        self.client_factory = client_factory or (lambda token: LocalClient(port=port, token=token))
        self.clock = clock
        self.lock = threading.RLock()
        self.active = threading.Lock()
        self.rate = deque()
        self.epoch = 0
        self.secret = ''
        self.closed = False
        self.error = ''
        self.preferences = self.root / 'ai-access.json'
        self.discovery = self.root / 'ai-cli.json'
        try:
            saved = state.read_json(self.preferences)
        except (OSError, ValueError):
            saved = {}
            self.error = '运维 配置不可读，访问已停用'
        self.enabled = saved.get('enabled') is True
        self.task_control = self.enabled and saved.get('task_control') is True
        self.owner = str(saved.get('owner') or '')
        tools = self.root / 'cli'
        try:
            tools.mkdir(parents=True, exist_ok=True)
            for name in ('offer-cli.cmd', 'offer-cli.ps1'):
                data = Path(__file__).with_name(name).read_bytes()
                destination = tools / name
                if not destination.exists() or destination.read_bytes() != data:
                    destination.write_bytes(data)
            self.discovery.unlink(missing_ok=True)
        except OSError:
            self.error = '运维 工具不可用，访问已停用'
        if self.error: self.enabled = self.task_control = False
        if self.enabled:
            try:
                user = self.identity.member(self.session.load())
                if str(user['id']) != self.owner: self.revoke()
                else: self.publish()
            except HTTPException:
                self.revoke()

    def state(self):
        with self.lock:
            return {'enabled': self.enabled, 'task_control': self.task_control,
                    'running': bool(self.secret) and not self.closed,
                    'error': self.error,
                    'cli_path': str(self.root / 'cli' / 'offer-cli.cmd'), 'discovery_path': str(self.discovery)}

    def persist(self):
        state.write_json(self.preferences, dict(enabled=self.enabled, task_control=self.task_control, owner=self.owner))

    def publish(self):
        secret = secrets.token_hex(32)
        protected = protect(secret)
        state.write_json(self.discovery, dict(version=1, pid=__import__('os').getpid(),
            endpoint=f'http://127.0.0.1:{self.port}/api/desktop/local-cli', credential=protected,
            protection='windows-dpapi-current-user', cliPath=str(self.root / 'cli' / 'offer-cli.cmd')))
        self.secret = secret

    def revoke(self):
        with self.lock:
            self.epoch += 1
            self.secret = ''
            self.enabled = self.task_control = False
            self.owner = ''
            self.discovery.unlink(missing_ok=True)
            self.persist()

    def session_changed(self, token, user=None):
        with self.lock:
            if not token or (self.owner and str((user or {}).get('id', '')) != self.owner):
                self.revoke()

    def configure(self, enabled, task_control, user):
        with self.lock:
            if self.closed: raise HTTPException(503, '软件正在关闭')
            if self.error: raise HTTPException(503, self.error)
            if not enabled:
                self.revoke()
            else:
                if self.owner and self.owner != str(user['id']): self.revoke()
                self.enabled = True
                self.owner = str(user['id'])
                self.task_control = task_control
                self.epoch += 1
                try:
                    self.publish()
                    self.persist()
                except Exception:
                    self.revoke()
                    raise HTTPException(503, '无法创建运维 访问凭据') from None
            return self.state()

    def close(self):
        with self.lock:
            self.closed = True
            self.epoch += 1
            self.secret = ''
            self.discovery.unlink(missing_ok=True)

    def authenticate(self, credential, *, count=False):
        with self.lock:
            if self.closed or not self.enabled or not self.secret:
                raise HTTPException(403, '运维 访问未启用')
            if not hmac.compare_digest(credential.encode('utf-8'), self.secret.encode('ascii')):
                raise HTTPException(401, '运维 凭据无效')
            if count:
                now = self.clock()
                while self.rate and now - self.rate[0] >= 60: self.rate.popleft()
                if len(self.rate) >= 60: raise HTTPException(429, '运维 请求过多')
                self.rate.append(now)

    def execute(self, argv, credential):
        self.authenticate(credential, count=True)
        if not self.active.acquire(blocking=False): raise HTTPException(429, '已有运维 命令正在处理')
        command, apply, code = '', False, 6
        try:
            parser, leaves = build_parser()
            if '--help' in argv: raise CLIError('invalid_arguments', '使用 capabilities 查询命令和参数。', 2)
            args = parser.parse_args(argv)
            command, apply = args.command, args.apply
            with self.lock:
                self.authenticate(credential)
                token = self.session.load()
                try: user = self.identity.member(token)
                except HTTPException as error:
                    if error.status_code in (401, 403): self.revoke()
                    raise
                if str(user['id']) != self.owner:
                    self.revoke()
                    raise HTTPException(403, '登录身份已变化，请在软件中重新开启运维 访问')
                epoch = self.epoch
                if command == 'capabilities':
                    code = 0
                    return {'ok': True, 'data': {**capabilities(leaves), 'access': self.state()}}, code, None
                request = request_for(args)
                mutation = request['method'] != 'GET' and command != 'platforms check'
                if args.dry_run or (mutation and not apply):
                    code = 0
                    return {'ok': True, 'data': {**request, 'dry_run': True, 'requires_apply': mutation}}, code, None
                if mutation and not self.task_control: raise HTTPException(403, '未允许运维 操作')
            with self.client_factory(token) as client:
                # Check revocation again at the actual dispatch boundary.
                with self.lock:
                    if epoch != self.epoch: raise HTTPException(409, '授权已变化，请查询任务确认结果')
                if command in ('media posts export','media related export'):
                    payload = self.export(client, request)
                    result = None
                else:
                    payload = None
                    result = client.request(**request)
            with self.lock:
                if epoch != self.epoch: raise HTTPException(409, '授权已撤销；操作结果可能已提交，请查询任务')
            code = 0
            return {'ok': True, 'data': result}, code, payload
        except CLIError as error:
            code = error.exit_code
            return {'ok': False, 'error': {'code': error.code, 'message': str(error)}}, code, None
        except HTTPException as error:
            code = 4 if error.status_code in (401, 403) else 5
            raise
        finally:
            self.audit(command, apply, code)
            self.active.release()

    @staticmethod
    def export(client, request):
        chunks, size = [], 0
        with client.http.stream('GET', request['path'], params=request.get('params')) as response:
            check_response(response)
            if response.headers.get('content-type', '').split(';')[0] != 'text/csv':
                raise CLIError('invalid_response', '导出接口未返回 CSV 文件。')
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > 32 * 1024 * 1024: raise CLIError('export_limit', '导出超过 32 MiB，请缩小筛选范围。', 5)
                chunks.append(chunk)
        return b''.join(chunks)

    def audit(self, command, apply, code):
        try:
            folder = self.root / 'logs'
            folder.mkdir(exist_ok=True)
            path = folder / 'cli-audit.jsonl'
            if path.exists() and path.stat().st_size > 1024 * 1024: path.replace(path.with_suffix('.jsonl.1'))
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(dict(at=time.time(), command=command, owner=self.owner,
                                             apply=apply, exit_code=code)) + '\n')
        except OSError:
            # Never retry a task merely because its diagnostic log failed.
            pass
