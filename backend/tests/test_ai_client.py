"""Official wire-format fixtures; no external AI requests or personal documents."""
import base64
import json
import unittest
from unittest.mock import patch

import httpx

from app import ai_client
from app.config import Settings
from app.ai_providers import is_deepseek_official, validate_output_limit


class AIClientTest(unittest.TestCase):
    def test_image_bytes_use_the_selected_protocol_without_remote_image_urls(self):
        image={'mime':'image/png','data':b'local-png-fixture'}
        config=Settings(_env_file=None,ai_settings_path='',deepseek_api_key='fixture',deepseek_model='vision',deepseek_base_url='https://ai.example/v1')
        responses={'openai':{'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]},
            'openai_responses':{'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':'{}'}]}]},
            'anthropic':{'stop_reason':'end_turn','content':[{'type':'text','text':'{}'}]}}
        for protocol,response in responses.items():
            requests=[];real=httpx.Client;config.ai_api_format=protocol
            def handle(request):requests.append(request);return httpx.Response(200,json=response)
            with patch.object(ai_client.httpx,'Client',side_effect=lambda **kw:real(transport=httpx.MockTransport(handle),**kw)):
                self.assertEqual(ai_client.generate_json('JSON','text',images=[image],config=config),{})
            payload=json.loads(requests[0].content)
            if protocol=='anthropic':
                part=payload['messages'][0]['content'][1]
                self.assertEqual(part,{'type':'image','source':{'type':'base64','media_type':'image/png','data':base64.b64encode(image['data']).decode()}})
            elif protocol=='openai_responses':
                self.assertEqual(payload['input'][0]['content'][1]['image_url'],'data:image/png;base64,'+base64.b64encode(image['data']).decode())
            else:
                self.assertEqual(payload['messages'][1]['content'][1]['image_url']['url'],'data:image/png;base64,'+base64.b64encode(image['data']).decode())
                self.assertEqual(payload['response_format'],{'type':'json_object'})

    def test_provider_rules_match_only_official_secure_addresses_and_accept_the_documented_bound(self):
        for base in ('https://api.deepseek.com', 'https://api.deepseek.com:443/v1'):
            self.assertTrue(is_deepseek_official(base))
            self.assertIsNone(validate_output_limit(base,393216))
            self.assertIsNone(validate_output_limit(base,None))
        for base in ('https://api.deepseek.com.evil.example', 'http://api.deepseek.com',
                     'https://api.deepseek.com:8443', 'https://user@api.deepseek.com',
                     'https://api.deepseek.com?token=x', 'https://api.deepseek.com#x',
                     'https://api.deepseek.com:invalid', 'invalid'):
            with self.subTest(base=base):
                self.assertFalse(is_deepseek_official(base))
                self.assertIsNone(validate_output_limit(base,1000000))

    def test_official_deepseek_uses_stable_json_and_disables_thinking_without_affecting_gateways(self):
        response = {'choices':[{'finish_reason':'stop','message':{'content':'{"ok":true}'}}]}
        for base in ('https://api.deepseek.com', 'https://api.deepseek.com/v1'):
            self.assertEqual(self.call('openai', response, pdf=None, base=base), {'ok':True})
            req = self.requests[0]
            payload = json.loads(req.content)
            self.assertEqual(str(req.url), base + '/chat/completions')
            self.assertEqual(payload['response_format'], {'type':'json_object'})
            self.assertEqual(payload['thinking'], {'type':'disabled'})
            self.assertEqual(payload['max_tokens'], 8192)
            self.assertNotIn('tools', payload)
        self.call('openai', response, pdf=None, base='https://api.deepseek.com.gateway.example')
        self.assertNotIn('thinking', json.loads(self.requests[0].content))

    def test_official_output_over_limit_is_rejected_before_a_request(self):
        config = Settings(_env_file=None, ai_api_format='openai', deepseek_api_key='fixture',
            deepseek_model='deepseek-flash', deepseek_base_url='https://api.deepseek.com', deepseek_max_tokens=512000)
        with patch.object(ai_client.httpx,'Client') as client, self.assertRaises(ai_client.AIError) as error:
            ai_client.generate_json('Return JSON: {"ok":true}', 'text', config=config)
        self.assertIn('393216', str(error.exception))
        client.assert_not_called()

    def test_deepseek_blank_and_truncated_json_never_become_a_success(self):
        for content, reason in (('   ', 'stop'), ('{"ok":', 'length')):
            with self.subTest(reason=reason), self.assertRaises(ai_client.AIError):
                self.call('openai', {'choices':[{'finish_reason':reason,'message':{'content':content}}]},
                          pdf=None, base='https://api.deepseek.com')

    def test_a_frozen_model_configuration_is_used_without_rereading_changed_settings(self):
        config=Settings(_env_file=None,ai_api_format='openai',deepseek_api_key='fixture-key',
            deepseek_base_url='https://gateway.example/v1',deepseek_model='captured-model')
        requests=[]
        def handler(request):
            requests.append(request)
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':'{"ok":true}'}}]})
        real_client=httpx.Client
        with patch.object(ai_client,'current_config',side_effect=AssertionError('must use the supplied snapshot')),\
             patch.object(ai_client.httpx,'Client',side_effect=lambda **kw:real_client(transport=httpx.MockTransport(handler),**kw)):
            self.assertEqual(ai_client.generate_json('rules','text',config=config),{'ok':True})
        self.assertEqual(json.loads(requests[0].content)['model'],'captured-model')
        self.assertEqual(requests[0].headers['authorization'],'Bearer fixture-key')

    def call(self, protocol, response, *, pdf=b'%PDF-fixture', status=200, base=None):
        self.requests = []
        def handle(request):
            self.requests.append(request)
            return httpx.Response(status, json=response)
        config = Settings(_env_file=None, ai_api_format=protocol, deepseek_api_key='secret-test',
                          deepseek_base_url=base or 'https://gateway.example/v1', deepseek_model='file-model', deepseek_max_tokens=8192)
        real_client = httpx.Client
        with patch.object(ai_client, 'settings', config), patch.object(ai_client.httpx, 'Client',
                side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw)), \
                patch.object(ai_client.time, 'sleep'):
            return ai_client.generate_json('system rules', 'summarize', pdf=pdf)

    def test_openai_chat_pdf_is_inline_file_not_ocr_text(self):
        result = self.call('openai', {'choices':[{'finish_reason':'stop','message':{'content':'{"name":"张"}'}}]})
        req = self.requests[0]
        self.assertEqual(str(req.url), 'https://gateway.example/v1/chat/completions')
        self.assertEqual(req.headers['authorization'], 'Bearer secret-test')
        payload = json.loads(req.content)
        part = payload['messages'][1]['content'][0]
        self.assertEqual(part, {'type':'file','file':{'filename':'document.pdf',
            'file_data':'data:application/pdf;base64,' + base64.b64encode(b'%PDF-fixture').decode()}})
        self.assertEqual(result, {'name':'张'})

    def test_responses_pdf_and_output_text_blocks(self):
        self.assertEqual(self.call('openai_responses', {'status':'completed','output':[
            {'type':'reasoning'}, {'type':'message','content':[{'type':'output_text','text':'{"ok":true}'}]}]}), {'ok':True})
        payload = json.loads(self.requests[0].content)
        self.assertEqual(self.requests[0].url.path, '/v1/responses')
        self.assertEqual(payload['input'][0]['content'][0]['type'], 'input_file')
        self.assertIn('max_output_tokens', payload)

    def test_anthropic_pdf_headers_and_split_output(self):
        result = self.call('anthropic', {'stop_reason':'end_turn','content':[
            {'type':'thinking','thinking':'hidden'}, {'type':'text','text':'{"ok":'}, {'type':'text','text':'true}'}]})
        req = self.requests[0]
        self.assertEqual(req.url.path, '/v1/messages')
        self.assertEqual(req.headers['x-api-key'], 'secret-test')
        self.assertEqual(req.headers['anthropic-version'], '2023-06-01')
        self.assertNotIn('authorization', req.headers)
        payload = json.loads(req.content)
        self.assertEqual(payload['system'], 'system rules')
        self.assertEqual(payload['messages'][0]['content'][0]['source'], {
            'type':'base64', 'media_type':'application/pdf','data':base64.b64encode(b'%PDF-fixture').decode()})
        self.assertEqual(result, {'ok':True})

    def test_text_calls_follow_selected_protocol(self):
        self.assertEqual(self.call('anthropic', {'stop_reason':'end_turn','content':[
            {'type':'text','text':'```json\n{"names":["甲"]}\n```'}]}, pdf=None), {'names':['甲']})
        self.assertEqual(json.loads(self.requests[0].content)['messages'][0]['content'],
                         [{'type':'text','text':'summarize'}])

    def test_truncation_and_refusals_fail_instead_of_saving_partial_result(self):
        cases = [('openai', {'choices':[{'finish_reason':'length','message':{'content':'{}'}}]}),
                 ('anthropic', {'stop_reason':'max_tokens','content':[{'type':'text','text':'{}'}]}),
                 ('openai_responses', {'status':'incomplete','output':[]}),
                 ('openai', {'choices':[{'finish_reason':'stop','message':{'refusal':'no'}}]})]
        for protocol, response in cases:
            with self.subTest(protocol=protocol), self.assertRaises(ai_client.AIError):
                self.call(protocol, response)

    def test_bad_json_wrong_shape_and_http_errors_are_sanitized(self):
        for content in ['secret-test private CV', '[]', 'null']:
            with self.assertRaises(ai_client.AIError) as error:
                self.call('openai', {'choices':[{'finish_reason':'stop','message':{'content':content}}]})
            self.assertNotIn('secret-test', str(error.exception))
        with self.assertRaises(ai_client.AIError) as error:
            self.call('anthropic', {'error':{'message':'secret-test private CV'}}, status=401)
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn('secret-test', str(error.exception))

    def test_gateway_base_without_version_adds_anthropic_version_once(self):
        self.call('anthropic', {'stop_reason':'end_turn','content':[{'type':'text','text':'{}'}]}, base='https://gateway.example')
        self.assertEqual(self.requests[0].url.path, '/v1/messages')

    def test_one_openai_format_routes_official_and_explicit_responses_without_fallback(self):
        response = {'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':'{}'}]}]}
        for base in ['https://api.openai.com/v1', 'https://gateway.example/v1/responses']:
            self.assertEqual(self.call('openai', response, base=base), {})
            self.assertEqual(self.requests[0].url.path, '/v1/responses')
            self.assertEqual(len(self.requests), 1)
        self.call('openai', {'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]},
                  base='https://api.openai.com/v1/chat/completions')
        self.assertEqual(self.requests[0].url.path, '/v1/chat/completions')

    def test_empty_optional_limits_are_omitted_for_openai_but_anthropic_has_required_bound(self):
        config = Settings(_env_file=None, deepseek_api_key='fixture', deepseek_model='test',
                          deepseek_base_url='https://gateway.example/v1')
        payloads = []
        real = httpx.Client
        def handle(request):
            payloads.append(json.loads(request.content))
            return httpx.Response(200, json={'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]})
        with patch.object(ai_client, 'settings', config), patch.object(ai_client.httpx, 'Client',
                side_effect=lambda **kw: real(transport=httpx.MockTransport(handle), **kw)):
            ai_client.generate_json('JSON', 'text')
        self.assertNotIn('max_tokens', payloads[0])
        self.assertNotIn('max_output_tokens', payloads[0])
        config.ai_api_format='anthropic'
        payload, _ = ai_client._payload(config, 'anthropic', 'JSON', 'text', None, None)
        self.assertEqual(payload['max_tokens'], 4096)

    def test_retry_budget_and_timeouts_are_bounded(self):
        with self.assertRaises(ai_client.AIError):
            self.call('anthropic', {'error':{'message':'private'}}, status=429)
        self.assertEqual(len(self.requests), 3)
        real_client = httpx.Client
        requests = []
        def timeout(request):
            requests.append(request)
            raise httpx.ReadTimeout('private upstream error', request=request)
        config = Settings(_env_file=None, deepseek_api_key='fixture', deepseek_model='test-model', deepseek_base_url='https://gateway.example/v1')
        with patch.object(ai_client, 'settings', config), patch.object(ai_client.httpx, 'Client',
                side_effect=lambda **kw: real_client(transport=httpx.MockTransport(timeout), **kw)), \
                patch.object(ai_client.time, 'sleep'), self.assertRaises(ai_client.AIError) as error:
            ai_client.generate_json('JSON', 'text')
        self.assertEqual(len(requests), 3)
        self.assertNotIn('private', str(error.exception))

    def test_invalid_protocol_address_and_missing_credentials_never_send_data(self):
        for changes in [{'ai_api_format':'unknown'}, {'deepseek_api_key':''},
                        {'deepseek_base_url':'https://secret@host.example'},
                        {'deepseek_base_url':'file:///tmp/data'}]:
            config = Settings(_env_file=None, deepseek_api_key='fixture', deepseek_model='test-model', deepseek_base_url='https://gateway.example/v1')
            for key, value in changes.items(): setattr(config, key, value)
            with self.subTest(changes=changes), patch.object(ai_client, 'settings', config), \
                    patch.object(ai_client.httpx, 'Client') as client, self.assertRaises(ai_client.AIError):
                ai_client.generate_json('JSON', 'text', pdf=b'%PDF-fixture')
            client.assert_not_called()


if __name__ == '__main__':
    unittest.main()
