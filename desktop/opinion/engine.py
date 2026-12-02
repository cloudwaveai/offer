import hashlib
import json
from app.ai_client import AIError, generate_json
from app.ai_config import current_config
from app.config import settings
from app.ai_prompts import PromptLibrary
from .contracts import validate_result, validation_problem
from .prompts import CONTRACT, INSTRUCTION, SCENE
from .images import prepare
from .. import state
from app.ai_providers import is_deepseek_official


def instruction(root):
    return PromptLibrary(root/'ai-prompts.json').resolve(SCENE) or INSTRUCTION


def model_ready():
    config=current_config(settings)
    return bool(config.deepseek_api_key.strip() and config.deepseek_model.strip() and config.deepseek_base_url.strip())


def assess(source,prompt,*,root=None):
    config=current_config(settings)
    source,images,missing=prepare(source,root or state.data_root())
    if images and is_deepseek_official(config.deepseek_base_url) and config.deepseek_model=='deepseek-v4-pro':
        raise AIError('当前DeepSeek模型不支持图片，请切换支持图片的模型后重判')
    config=config.model_copy(update={'deepseek_max_tokens':min(config.deepseek_max_tokens or 2400,2400),
                                     'deepseek_timeout_seconds':min(config.deepseek_timeout_seconds or 90,90)})
    result=generate_json(CONTRACT+'\n\n'+prompt,json.dumps(source,ensure_ascii=False),
                         images=images,max_tokens=2400,timeout=90,config=config,retry_rate_limits=False)
    try:result=validate_result(result,source)
    except ValueError as error:raise AIError('AI结果校验失败：'+validation_problem(error)+'，请重判') from error
    return result,{'model':config.deepseek_model,'protocol':config.ai_api_format,
                   'prompt_hash':hashlib.sha256((CONTRACT+prompt).encode()).hexdigest(),
                   'image_assets':[item['asset_id'] for item in source.get('images',[])],
                   'missing_images':len(missing)+source.get('missing_images',0)}
