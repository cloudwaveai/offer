"""Authenticated local API client."""
import os
from pathlib import Path
import sys
import tempfile

import httpx

from desktop import state


class CLIError(Exception):
    def __init__(self, code, message, exit_code=6):
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code


def load_session(root):
    """Read the active encrypted desktop session without consuming UI bootstrap."""
    try:
        config = state.read_json(root / 'settings.json')
        key = config.get('field_enc_key')
        if not isinstance(key, str) or not key.strip():
            raise ValueError('missing key')
        backend = str(Path(__file__).resolve().parents[2] / 'backend')
        if backend not in sys.path:
            sys.path.insert(0, backend)
        from app.config import settings
        from desktop.oa_session import OASession
        previous = settings.field_enc_key
        try:
            settings.field_enc_key = key
            filename = state.read_json(root / 'runtime.json').get('auth_session_file', 'oa-session.json')
            if filename not in ('oa-session.json', 'local-session.json'):
                raise ValueError('invalid session file')
            token = OASession(root / filename).load()
        finally:
            settings.field_enc_key = previous
        if not token or any(char.isspace() for char in token):
            raise ValueError('missing token')
        return token
    except Exception:
        raise CLIError('login_required', '采集工作台会话无法使用，请重新启动软件或登录。', 4) from None


def check_response(response):
    status = response.status_code
    if 200 <= status < 300:
        return
    codes = {
        401: ('login_required', '会话已失效，请重新启动采集工作台或登录。', 4),
        403: ('permission_denied', '当前成员没有操作权限。', 4),
        404: ('not_found', '记录或接口不存在。', 5),
        409: ('conflict', '操作被拒绝：请查询任务及平台状态，检查执行冲突或采集保护。', 5),
        429: ('rate_limited', '请求受限，已停止；不会自动重试。', 5),
    }
    if 300 <= status < 400:
        raise CLIError('redirect_refused', '本地接口发生重定向，已拒绝跟随。')
    if status in codes:
        raise CLIError(*codes[status])
    if status >= 500:
        raise CLIError('service_error', '软件内部服务暂不可用，请查看应用日志。')
    raise CLIError('request_rejected', '请求被接口拒绝，请核对命令参数。', 5)


class LocalClient:
    def __init__(self, root=None, transport=None, *, port=None, token=None):
        root = Path(root) if root is not None else state.data_root()
        try:
            if port is None:
                runtime = state.read_json(root / 'runtime.json')
                port = runtime.get('server_port')
        except (OSError, ValueError):
            raise CLIError('invalid_runtime', '无法读取软件运行信息，请先启动采集工作台。', 3) from None
        if type(port) is not int or not 1 <= port <= 65535:
            raise CLIError('invalid_runtime', '软件运行端口无效，请先启动采集工作台。', 3)
        token = load_session(root) if token is None else token
        self.http = httpx.Client(base_url=f'http://127.0.0.1:{port}',
                                 headers={'Authorization': 'Bearer ' + token},
                                 timeout=httpx.Timeout(30, connect=3),
                                 trust_env=False, follow_redirects=False, transport=transport)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def request(self, method, path, *, params=None, json=None):
        try:
            options = {'timeout': 70} if path in ('/api/desktop/media/sources/douyin/search','/api/desktop/media/sources/toutiao/search') else {}
            response = self.http.request(method, path, params=params, json=json, **options)
            check_response(response)
            result = response.json()
            if not isinstance(result, (dict, list)):
                raise ValueError('invalid response')
            return result
        except httpx.HTTPError:
            raise CLIError('connection_failed', '无法连接本地服务或请求超时；操作结果可能未确认，请查询任务，不会自动重试。', 3) from None
        except ValueError:
            raise CLIError('invalid_response', '本地接口返回了无法识别的数据。') from None

    def export(self, path, params, destination):
        destination = Path(destination).resolve()
        if destination.exists():
            raise CLIError('file_exists', '目标文件已存在，请使用新的文件名。', 5)
        temporary = None
        try:
            descriptor, filename = tempfile.mkstemp(prefix='.offer-export-', suffix='.tmp', dir=destination.parent)
            temporary = Path(filename)
            with os.fdopen(descriptor, 'wb') as output:
                with self.http.stream('GET', path, params=params) as response:
                    check_response(response)
                    if response.headers.get('content-type', '').split(';')[0] != 'text/csv':
                        raise CLIError('invalid_response', '导出接口未返回 CSV 文件。')
                    for chunk in response.iter_bytes():
                        output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            # Atomic no-clobber publication, including a concurrent file creator.
            os.link(temporary, destination)
            return {'path': str(destination), 'bytes': destination.stat().st_size}
        except FileExistsError:
            raise CLIError('file_exists', '目标文件已存在，请使用新的文件名。', 5) from None
        except OSError:
            raise CLIError('file_error', '无法保存文件，请检查目录、权限和磁盘空间。', 5) from None
        except httpx.HTTPError:
            raise CLIError('connection_failed', '下载中断，未保存不完整文件；不会自动重试。', 3) from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
