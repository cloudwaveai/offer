"""Configurable AI text and PDF transport."""
import base64
import json
import time
from urllib.parse import urlsplit
import httpx
from .config import settings
from .ai_config import current_config
from .ai_providers import is_deepseek_official, validate_output_limit


class AIError(RuntimeError):
    """Safe to show without exposing provider bodies or credentials."""
    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def generate_json(system, user, *, pdf=None, images=None, max_tokens=None, timeout=None, scene=None, config=None, retry_rate_limits=True):
    try: config = current_config(settings) if config is None else config.model_copy()
    except (OSError,ValueError) as error:
        raise AIError('AI 配置无法读取，请检查本地模型设置') from error
    protocol = config.ai_api_format
    if protocol not in ('openai', 'openai_responses', 'anthropic'):
        raise AIError('未知 AI 接口格式')
    if not config.deepseek_api_key.strip() or not config.deepseek_model.strip():
        raise AIError('请在 AI 设置中配置密钥和模型')
    if protocol == 'openai':
        address = urlsplit(config.deepseek_base_url)
        if not address.path.rstrip('/').endswith('/chat/completions') and (
                config.ai_openai_transport == 'responses' or address.path.rstrip('/').endswith('/responses')
                or address.hostname == 'api.openai.com'):
            protocol = 'openai_responses'
    if scene:
        from .ai_prompts import library
        try: custom = library().resolve(scene)
        except ValueError as error: raise AIError('提示词配置无法读取，请检查提示词设置') from error
        if custom:
            system += '\n\n当前场景的补充要求（保留上述输出结构与事实约束）：\n' + custom
    url = _endpoint(config.deepseek_base_url, protocol)
    limit = int(config.deepseek_max_tokens or max_tokens) if config.deepseek_max_tokens or max_tokens else None
    try: validate_output_limit(config.deepseek_base_url, limit)
    except ValueError as error: raise AIError(str(error)) from error
    seconds = int(config.deepseek_timeout_seconds or timeout or 300)
    payload, headers = _payload(config, protocol, system, user, pdf, limit, images)
    data = (_request(url,payload,headers,seconds) if retry_rate_limits
            else _request(url,payload,headers,seconds,retry_rate_limits=False))
    content = _content(data, protocol)
    return _json_object(content)


def _endpoint(base, protocol):
    base = base.strip().rstrip('/')
    parsed = urlsplit(base)
    if (parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise AIError('AI 服务地址必须是无凭据及查询参数的 HTTP(S) 地址')
    suffix = {'openai':'/chat/completions', 'openai_responses':'/responses', 'anthropic':'/messages'}[protocol]
    if base.endswith(suffix):
        return base
    if not parsed.path.strip('/') and (protocol != 'openai' or parsed.hostname == 'api.openai.com'):
        base += '/v1'
    return base + suffix


def _payload(config, protocol, system, user, pdf, limit, images=None):
    headers = {'Content-Type':'application/json'}
    text_type = 'input_text' if protocol == 'openai_responses' else 'text'
    parts = [{'type':text_type, 'text':user}]
    total = 0
    for image in images or ():
        if image['mime'] not in ('image/png','image/jpeg','image/gif','image/webp') or not isinstance(image['data'],bytes):
            raise AIError('图片格式不受支持')
        total += len(image['data'])
        if total > 32*1024*1024: raise AIError('单次判定图片总量超过32MiB，未发送请求')
        encoded = base64.b64encode(image['data']).decode('ascii')
        url = 'data:' + image['mime'] + ';base64,' + encoded
        if protocol == 'anthropic':
            parts.append({'type':'image','source':{'type':'base64','media_type':image['mime'],'data':encoded}})
        elif protocol == 'openai_responses':parts.append({'type':'input_image','image_url':url})
        else:parts.append({'type':'image_url','image_url':{'url':url}})
    if pdf is not None:
        encoded = base64.b64encode(pdf).decode('ascii')
        if protocol == 'anthropic':
            file = {'type':'document','source':{'type':'base64','media_type':'application/pdf','data':encoded}}
        else:
            file_data = {'filename':'document.pdf', 'file_data':'data:application/pdf;base64,' + encoded}
            file = ({'type':'file','file':file_data} if protocol == 'openai'
                    else {'type':'input_file', **file_data})
        parts.insert(0, file)
    payload = {'model':config.deepseek_model, 'stream':False}
    if protocol == 'anthropic':
        headers.update({'x-api-key':config.deepseek_api_key, 'anthropic-version':'2023-06-01'})
        payload.update(system=system, messages=[{'role':'user','content':parts}], max_tokens=limit or 4096)
    else:
        headers['Authorization'] = 'Bearer ' + config.deepseek_api_key
        if protocol == 'openai_responses':
            payload.update(instructions=system, input=[{'role':'user','content':parts}],
                           text={'format':{'type':'json_object'}}, store=False)
            if limit: payload['max_output_tokens'] = limit
        else:
            payload.update(messages=[{'role':'system','content':system},
                                     {'role':'user','content':parts if pdf is not None or images else user}],
                           response_format={'type':'json_object'})
            if is_deepseek_official(config.deepseek_base_url):
                payload['thinking'] = {'type':'disabled'}
            if limit: payload['max_tokens'] = limit
    return payload, headers


def _request(url, payload, headers, timeout, *, retry_rate_limits=True):
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        for attempt in range(3):
            try:
                response = client.post(url, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.NetworkError) as error:
                if attempt == 2:
                    raise AIError('AI 服务连接失败或超时，请检查服务地址和网络') from error
                time.sleep(2 ** attempt)
                continue
            if response.status_code==429 and not retry_rate_limits:
                raise AIError('AI 服务请求受限（HTTP 429），后续判定暂停派发',status_code=429)
            if response.status_code in (429, 500, 502, 503, 504, 529) and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            if response.status_code != 200:
                # Provider error bodies may echo document content, keys or full URLs.
                raise AIError(f'AI 服务返回 HTTP {response.status_code}，请检查接口、模型及文件支持能力',status_code=response.status_code)
            try:
                data = response.json()
            except ValueError as error:
                raise AIError('AI 服务返回无效响应') from error
            if not isinstance(data, dict) or data.get('error'):
                raise AIError('AI 服务返回错误响应')
            return data


def _content(data, protocol):
    if protocol == 'anthropic':
        if data.get('stop_reason') not in ('end_turn', 'stop_sequence'):
            raise AIError('AI 输出未完成、被拒绝或已截断，请检查输出上限')
        blocks = data.get('content')
        return _text_blocks(blocks, 'text')
    if protocol == 'openai_responses':
        if data.get('status') != 'completed':
            raise AIError('AI 输出未完成、被拒绝或已截断，请检查输出上限')
        output = data.get('output')
        if not isinstance(output, list):
            raise AIError('AI 返回缺少输出内容')
        return ''.join(_text_blocks(item.get('content'), 'output_text')
                       for item in output if isinstance(item, dict) and item.get('type') == 'message')
    choices = data.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise AIError('AI 返回缺少输出内容')
    choice = choices[0]
    message = choice.get('message') or {}
    if choice.get('finish_reason') != 'stop' or not isinstance(message, dict) or message.get('refusal'):
        raise AIError('AI 输出未完成、被拒绝或已截断，请检查输出上限')
    return message.get('content')


def _text_blocks(blocks, kind):
    if not isinstance(blocks, list):
        raise AIError('AI 返回缺少输出内容')
    return ''.join(item['text'] for item in blocks if isinstance(item, dict)
                   and item.get('type') == kind and isinstance(item.get('text'), str))


def _json_object(content):
    if not isinstance(content, str) or not content.strip():
        raise AIError('AI 返回内容为空')
    content = content.strip()
    if content.startswith('```') and content.endswith('```'):
        content = content.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
    try:
        value = json.loads(content)
    except ValueError as error:
        raise AIError('AI 返回非合法 JSON，请检查模型及总结要求') from error
    if not isinstance(value, dict):
        raise AIError('AI 返回必须是 JSON 对象')
    return value
