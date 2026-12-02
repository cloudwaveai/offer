from .. import state
from ..model_settings import CONFIG_LOCK


class OpinionSettings:
    def __init__(self,root):self.path=root/'settings.json'

    def load(self):
        values=state.read_json(self.path)
        value=values.get('opinion_auto_analysis',False)
        if type(value) is not bool:raise ValueError('舆情自动分析配置无效')
        concurrency=values.get('opinion_concurrency',2)
        if type(concurrency) is not int or not 1<=concurrency<=4:raise ValueError('舆情判定并发数无效')
        return {'auto_enabled':value,'concurrency':concurrency}

    def save(self,enabled=None,concurrency=None):
        if enabled is not None and type(enabled) is not bool:raise ValueError('自动分析开关必须为布尔值')
        if concurrency is not None and (type(concurrency) is not int or not 1<=concurrency<=4):raise ValueError('并发数须为1至4')
        with CONFIG_LOCK:
            values=state.read_json(self.path)
            if enabled is not None:values['opinion_auto_analysis']=enabled
            if concurrency is not None:values['opinion_concurrency']=concurrency
            state.write_json(self.path,values)
        return self.load()
