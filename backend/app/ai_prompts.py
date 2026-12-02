"""Local, scene-bound prompt templates. Original business output contracts remain enforced."""
import json
import os
from pathlib import Path
import tempfile
from threading import RLock
from uuid import uuid4

from .config import settings

SCENES = {'resume_summary':'简历总结', 'resume_names':'姓名解析', 'person_match':'人员比对', 'leak_check':'泄密校验',
          'insurance_opinion':'保险行业舆情研判'}
_lock = RLock()


class PromptLibrary:
    def __init__(self, path): self.path = Path(path)

    def snapshot(self):
        if not self.path.exists(): return {'items':[], 'bindings':{}}
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or set(data) != {'items','bindings'}:
                raise ValueError()
            if not isinstance(data['items'], list) or not isinstance(data['bindings'], dict): raise ValueError()
            items = {item['id']: item for item in data['items']}
            if len(items) != len(data['items']): raise ValueError()
            for item in data['items']:
                if set(item) != {'id','name','scene','content'}: raise ValueError()
                self._fields(item['name'], item['scene'], item['content'])
            for scene, key in data['bindings'].items():
                if key not in items or items[key]['scene'] != scene: raise ValueError()
            return data
        except (ValueError, TypeError, KeyError, OSError) as error:
            raise ValueError('提示词文件无法读取，请恢复原文件；未重置内容') from error

    @staticmethod
    def _fields(name, scene, content):
        limits = ((name,100), (scene,64), (content,20000))
        if any(not isinstance(value,str) or not value.strip() or len(value)>limit for value,limit in limits):
            raise ValueError('请填写名称、场景和提示词，长度不能超出限制')
        return dict(name=name.strip(), scene=scene.strip(), content=content.strip())

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix='.ai-prompts-', suffix='.tmp', dir=self.path.parent)
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def save(self, name, scene, content, key=None):
        fields = self._fields(name, scene, content)
        with _lock:
            data = self.snapshot()
            prior = next((item for item in data['items'] if item['id'] == key), None)
            if key is not None and prior is None: raise KeyError('提示词不存在')
            if prior is None and len(data['items']) >= 200: raise ValueError('提示词最多 200 套')
            item = {'id': key or uuid4().hex, **fields}
            if prior:
                data['items'] = [item if row['id'] == key else row for row in data['items']]
                if prior['scene'] != fields['scene']:
                    data['bindings'] = {scene: value for scene,value in data['bindings'].items() if value != key}
            else:
                data['items'].append(item)
            self._write(data)
            return item

    def bind(self, scene, key):
        with _lock:
            data = self.snapshot()
            if key is None:
                data['bindings'].pop(scene, None)
            else:
                item = next((item for item in data['items'] if item['id'] == key), None)
                if item is None: raise KeyError('提示词不存在')
                if item['scene'] != scene: raise ValueError('提示词与场景不匹配')
                data['bindings'][scene] = key
            self._write(data)
            return data

    def delete(self, key):
        with _lock:
            data = self.snapshot()
            if not any(item['id'] == key for item in data['items']): raise KeyError('提示词不存在')
            data['items'] = [item for item in data['items'] if item['id'] != key]
            data['bindings'] = {scene: value for scene,value in data['bindings'].items() if value != key}
            self._write(data)

    def resolve(self, scene):
        data = self.snapshot()
        key = data['bindings'].get(scene)
        return next((item['content'] for item in data['items'] if item['id'] == key), '')


def library():
    path = settings.ai_prompts_path or str(Path(settings.resume_upload_dir).resolve().parent / 'ai-prompts.json')
    return PromptLibrary(path)
