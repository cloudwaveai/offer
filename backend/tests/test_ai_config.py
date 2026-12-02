import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx
from app import ai_client
from app.config import Settings


class CurrentAIConfigTest(unittest.TestCase):
    def test_switch_is_applied_to_next_ai_request_and_an_inflight_call_keeps_its_snapshot(self):
        with tempfile.TemporaryDirectory(prefix='offer-ai-current-') as directory:
            path=Path(directory)/'settings.json'
            first=dict(ai_api_format='openai',deepseek_base_url='https://first.example/v1',deepseek_model='first',
                       deepseek_api_key='first-key',deepseek_max_tokens=128000,deepseek_timeout_seconds=90)
            second={**first,'deepseek_model':'second','deepseek_api_key':'second-key','deepseek_max_tokens':512000}
            path.write_text(json.dumps(first),encoding='utf-8')
            config=Settings(_env_file=None,ai_settings_path=str(path))
            requests=[]
            def send(url,payload,headers,timeout):
                requests.append((payload['model'],headers['Authorization'],payload['max_tokens'],timeout))
                path.write_text(json.dumps(second),encoding='utf-8')
                return {'choices':[{'finish_reason':'stop','message':{'content':'{"ok":true}'}}]}
            with patch.object(ai_client,'settings',config),patch.object(ai_client,'_request',side_effect=send):
                self.assertEqual(ai_client.generate_json('JSON','text'),{'ok':True})
                self.assertEqual(ai_client.generate_json('JSON','text'),{'ok':True})
            self.assertEqual(requests,[('first','Bearer first-key',128000,90),('second','Bearer second-key',512000,90)])
            path.write_text('{broken',encoding='utf-8')
            with patch.object(ai_client,'settings',config),patch.object(ai_client,'_request') as request:
                with self.assertRaises(ai_client.AIError): ai_client.generate_json('JSON','text')
                request.assert_not_called()


if __name__ == '__main__': unittest.main()
