"""Resolve a single current AI configuration per request."""
import json
from pathlib import Path

FIELDS = ('ai_api_format','ai_openai_transport','deepseek_api_key','deepseek_base_url',
          'deepseek_model','deepseek_max_tokens','deepseek_timeout_seconds')


def current_config(config):
    if not config.ai_settings_path: return config.model_copy()
    data=json.loads(Path(config.ai_settings_path).read_text(encoding='utf-8'))
    if not isinstance(data,dict): raise ValueError('AI 配置格式无效')
    values={key:data.get(key,getattr(config,key)) for key in FIELDS}
    if any(not isinstance(values[key],str) for key in FIELDS[:5]): raise ValueError('AI 配置格式无效')
    for key,limit in [('deepseek_max_tokens',1000000),('deepseek_timeout_seconds',1800)]:
        value=values[key]
        if value is not None and (type(value) is not int or not 1 <= value <= limit): raise ValueError('AI 配置范围无效')
    return config.model_copy(update=values)
