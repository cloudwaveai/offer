"""Atomic local model registry and the compatible current-model configuration."""
from pathlib import Path
from threading import RLock
from uuid import uuid4
from . import state
from .service_settings import display_values, update_values

CONFIG_LOCK = RLock()
FIELDS = {'protocol':'ai_api_format', 'base_url':'deepseek_base_url', 'model':'deepseek_model',
          'max_tokens':'deepseek_max_tokens', 'timeout':'deepseek_timeout_seconds'}
AI_FIELDS = frozenset((*FIELDS.values(), 'deepseek_api_key', 'ai_openai_transport'))


def _normalize(body):
    if not isinstance(body.get('name'),str) or not body['name'].strip() or len(body['name']) > 100:
        raise ValueError('请填写模型配置名称，最多 100 字')
    if type(body.get('enabled',True)) is not bool: raise ValueError('启用状态无效')
    values = {field: '' if body.get(key) is None else str(body[key]) for key,field in FIELDS.items()}
    values['ai_api_format'] = values['ai_api_format'] or 'openai'
    valid = update_values({}, values, state.SERVICE_FIELDS, state.SECRET_FIELDS)
    result = {key:valid[field] for key,field in FIELDS.items()}
    if len(result['model']) > 128 or len(result['base_url']) > 2048: raise ValueError('模型或地址过长')
    return dict(name=body['name'].strip(), enabled=body.get('enabled',True), **result)


def _from_legacy(config):
    protocol = config.get('ai_api_format','openai')
    body = {key:config.get(field) for key,field in FIELDS.items()}
    body.update(name=(config.get('deepseek_model') or '原有配置')[:100], protocol='openai' if protocol == 'openai_responses' else protocol)
    item = _normalize(body)
    item['transport'] = 'responses' if protocol == 'openai_responses' else config.get('ai_openai_transport','')
    return item


def _ready(item):
    return bool(item['enabled'] and item['key'] and item['model'] and item['base_url'])


def _apply(config):
    from app.crypto import decrypt
    registry = config['ai_models']
    item = next((row for row in registry['items'] if row['id'] == registry['active']), None)
    for key,field in FIELDS.items():
        config[field] = item[key] if item else ('openai' if key == 'protocol' else None if key in ('max_tokens','timeout') else '')
    config['deepseek_api_key'] = decrypt(item['key']) if item else ''
    config['ai_openai_transport'] = item.get('transport','') if item else ''
    config['ai_configuration_saved'] = True


def sync_legacy(config):
    """Keep older settings clients editing the active record, in the same write."""
    from app.crypto import encrypt
    registry = config['ai_models']
    item = next((row for row in registry['items'] if row['id'] == registry['active']), None)
    fields = _from_legacy(config)
    if item is None:
        item = dict(id=uuid4().hex, **fields); registry['items'].append(item); registry['active'] = item['id']
    else:
        fields['name'] = item['name']; fields['enabled'] = item['enabled']; item.update(fields)
    item['key'] = encrypt(config.get('deepseek_api_key',''))
    return config


class ModelSettings:
    def __init__(self, path): self.path = Path(path)

    def _read(self):
        from app.crypto import decrypt, is_encrypted
        try:
            config = state.read_json(self.path)
            registry = config.get('ai_models')
            if registry is None:
                config['ai_models'] = {'version':1, 'items':[], 'active':None}
                view = display_values(config, state.SERVICE_FIELDS, state.SECRET_FIELDS)
                if config.get('deepseek_api_key') or any(view.get(field) for field in FIELDS.values() if field != 'ai_api_format'):
                    sync_legacy(config)
                state.write_json(self.path,config)
                return config
            if (set(registry) != {'version','items','active'} or registry['version'] != 1
                    or not isinstance(registry['items'],list) or len(registry['items']) > 200): raise ValueError()
            ids = set()
            for item in registry['items']:
                if set(item) != {'id','name','enabled',*FIELDS,'key','transport'}: raise ValueError()
                if not isinstance(item['id'],str) or not item['id'] or item['id'] in ids: raise ValueError()
                ids.add(item['id']); _normalize(item)
                if not isinstance(item['key'],str) or (item['key'] and not is_encrypted(item['key'])): raise ValueError()
                if item['transport'] not in ('','responses'): raise ValueError()
                decrypt(item['key'])
            if registry['active'] is not None and registry['active'] not in ids: raise ValueError()
            return config
        except OSError: raise
        except Exception as error:
            raise ValueError('模型配置无法读取，请恢复原配置；未重置内容') from error

    def ensure(self):
        with CONFIG_LOCK: return self._read()

    @staticmethod
    def _public(item, active):
        return {key:value for key,value in item.items() if key not in ('key','transport')} | {
            'is_active':item['id'] == active, 'key_set':bool(item['key']), 'ready':_ready(item)}

    def list(self, page=1, page_size=5):
        if type(page) is not int or page < 1 or page_size not in (5,10,20): raise ValueError('分页参数无效')
        with CONFIG_LOCK:
            registry = self._read()['ai_models']; total = len(registry['items'])
            page = min(page,max(1,(total+page_size-1)//page_size)); start = (page-1)*page_size
            return {'items':[self._public(item,registry['active']) for item in registry['items'][start:start+page_size]],
                    'total':total, 'page':page, 'page_size':page_size}

    def save(self, body, key=None):
        from app.crypto import encrypt, is_encrypted
        from app.ai_providers import validate_output_limit
        fields = _normalize(body)
        validate_output_limit(fields['base_url'], fields['max_tokens'])
        raw_key = body.get('api_key','')
        if not isinstance(raw_key,str) or len(raw_key) > 4096 or is_encrypted(raw_key.strip()):
            raise ValueError('API 密钥无效或过长')
        with CONFIG_LOCK:
            config = self._read(); registry = config['ai_models']
            prior = next((item for item in registry['items'] if item['id'] == key),None)
            if key is not None and prior is None: raise KeyError('模型配置不存在')
            if prior is None and len(registry['items']) >= 200: raise ValueError('模型配置最多 200 套')
            item = dict(id=key or uuid4().hex, **fields,
                        key=encrypt(raw_key.strip()) if raw_key.strip() else (prior['key'] if prior else ''),
                        transport=prior.get('transport','') if prior and prior['base_url'] == fields['base_url'] else '')
            if body.get('clear_key'): item['key'] = ''
            if prior: registry['items'] = [item if row['id'] == key else row for row in registry['items']]
            else: registry['items'].append(item)
            if registry['active'] == item['id'] and not item['enabled']: registry['active'] = None
            if registry['active'] is None:
                registry['active'] = next((row['id'] for row in registry['items'] if _ready(row)),None)
            _apply(config); state.write_json(self.path,config)
            return self._public(item,registry['active'])

    def activate(self, key):
        with CONFIG_LOCK:
            config = self._read(); registry = config['ai_models']
            item = next((row for row in registry['items'] if row['id'] == key),None)
            if item is None: raise KeyError('模型配置不存在')
            if not _ready(item): raise ValueError('请先启用并填写服务地址、模型和 API 密钥')
            registry['active'] = key; _apply(config); state.write_json(self.path,config)
            return self._public(item,key)

    def delete(self, key):
        with CONFIG_LOCK:
            config = self._read(); registry = config['ai_models']
            if not any(row['id'] == key for row in registry['items']): raise KeyError('模型配置不存在')
            registry['items'] = [row for row in registry['items'] if row['id'] != key]
            if registry['active'] == key:
                registry['active'] = next((row['id'] for row in registry['items'] if _ready(row)),None)
            _apply(config); state.write_json(self.path,config)
