"""Presentation and validation of local service configuration."""

AI_INPUTS = ('deepseek_base_url', 'deepseek_model', 'deepseek_api_key',
             'deepseek_max_tokens', 'deepseek_timeout_seconds')
LEGACY_DEFAULTS = {'deepseek_base_url': 'https://api.deepseek.com', 'deepseek_model': 'deepseek-v4-flash',
                   'deepseek_max_tokens': 8192, 'deepseek_timeout_seconds': 300}


def display_values(config, fields, secrets):
    values = {key: '' if key in secrets or config.get(key) is None else config.get(key, '') for key in fields}
    generated = (not config.get('ai_configuration_saved') and not config.get('deepseek_api_key')
                 and config.get('deepseek_base_url') in (None, '', LEGACY_DEFAULTS['deepseek_base_url'])
                 and config.get('deepseek_model') in (None, '', LEGACY_DEFAULTS['deepseek_model'])
                 and config.get('deepseek_max_tokens') in (None, '', 8192, 50000)
                 and config.get('deepseek_timeout_seconds') in (None, '', 300))
    if generated:
        for key in AI_INPUTS:
            values[key] = ''
    if values.get('ai_api_format') == 'openai_responses':
        values['ai_api_format'] = 'openai'
    return values


def update_values(config, updates, fields, secrets):
    from urllib.parse import urlsplit
    result = dict(config)
    for key, raw in updates.items():
        if key not in fields:
            raise ValueError('未知配置项')
        value = raw.strip()
        if key in secrets and not value:
            continue
        if key.endswith('_url') and value:
            parsed = urlsplit(value)
            if (parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username
                    or parsed.password or parsed.query or parsed.fragment):
                raise ValueError('服务地址必须是无凭据及查询参数的 HTTP(S) 地址')
        if key == 'ocr_service_url' and not value:
            raise ValueError('服务地址不能为空')
        if key == 'ai_api_format' and value not in ('openai','anthropic'):
            raise ValueError('未知 AI 接口格式')
        if key in ('deepseek_max_tokens','deepseek_timeout_seconds'):
            limit = 1000000 if key == 'deepseek_max_tokens' else 1800
            if value and (not value.isascii() or not value.isdigit() or not 1 <= int(value) <= limit):
                raise ValueError('输出上限或超时超出范围')
            value = int(value) if value else None
        result[key] = value
    if updates.get('ai_api_format') == 'openai' and config.get('ai_api_format') == 'openai_responses':
        result['ai_openai_transport'] = 'responses'
    if 'deepseek_base_url' in updates and result.get('deepseek_base_url') != config.get('deepseek_base_url'):
        result.pop('ai_openai_transport', None)
    if any(key in updates for key in AI_INPUTS):
        result['ai_configuration_saved'] = True
    return result
