import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import httpx
from app.config import Settings
from app.ai_client import AIError
from desktop.opinion import engine, images
from desktop.opinion.prompts import INSTRUCTION
from desktop.tests.test_opinion import judgement

PNG=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6RoAAAAASUVORK5CYII=')
ASSET=hashlib.sha256(PNG).hexdigest()+'.png'


class OpinionImagesTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='offer-opinion-images-');self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.directory=self.root/'media-assets';self.directory.mkdir()
        (self.directory/ASSET).write_bytes(PNG)
        self.source={'title':'保险投诉','content':'保险理赔未解决。','images':[{'asset_id':ASSET}]}

    def test_image_review_flag_is_preserved_exactly_as_returned_by_the_model(self):
        source=self.source|{'title':'企业信息','content':'企业信息查询服务。'}
        value=judgement(source)|{'relevance':'unrelated','tone':'neutral','is_negative':False,'risk_level':'none',
            'categories':['other'],'needs_review':False,'image_evidence':[{'asset_id':ASSET,'description':'企业查询服务的宣传图'}]}
        config=Settings(_env_file=None,ai_settings_path='',deepseek_model='deepseek-flash',deepseek_base_url='https://api.deepseek.com')
        with patch.object(engine,'current_config',return_value=config),patch.object(engine,'generate_json',return_value=value):
            result,_=engine.assess(source,INSTRUCTION,root=self.root)
        self.assertFalse(result['needs_review'])
        self.assertEqual(result,value)

    def test_wrong_types_and_invented_image_references_are_still_reported(self):
        base=judgement(self.source)|{'image_evidence':[{'asset_id':ASSET,'description':'图片投诉文字'}]}
        for altered in ({'needs_review':'false'},{'needs_review':False,'image_evidence':[{'asset_id':'b'*64+'.png','description':'没有传入的图片'}]},
                        {'evidence':['原文没有的监管处罚']}):
            with self.subTest(altered=altered),patch.object(engine,'generate_json',return_value=base|altered),self.assertRaises(AIError):
                engine.assess(self.source,INSTRUCTION,root=self.root)

    def test_invalid_output_reports_the_field_without_echoing_provider_content(self):
        private='private-provider-text-should-not-appear'
        for changed,label in (({'risk_level':private},'风险等级'),({private:private},'判定字段关系'),
                              ({'evidence':[private]},'正文证据')):
            with self.subTest(label=label),patch.object(engine,'generate_json',return_value=judgement(self.source)|changed),self.assertRaises(AIError) as error:
                engine.assess(self.source,INSTRUCTION,root=self.root)
            self.assertIn(label,str(error.exception))
            self.assertNotIn(private,str(error.exception))

    def test_local_saved_picture_is_sent_as_bytes_and_provenance_is_kept(self):
        requests=[];real=httpx.Client
        config=Settings(_env_file=None,ai_settings_path='',deepseek_api_key='fixture',deepseek_base_url='https://api.deepseek.com',deepseek_model='deepseek-flash')
        value=judgement(self.source)|{'evidence':[],'image_evidence':[{'asset_id':ASSET,'description':'图片中的投诉文字'}]}
        def handle(request):
            requests.append(request)
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(value,ensure_ascii=False)}}]})
        with patch.object(engine,'current_config',return_value=config),patch('app.ai_client.httpx.Client',side_effect=lambda **kw:real(transport=httpx.MockTransport(handle),**kw)):
            result,metadata=engine.assess(self.source,INSTRUCTION,root=self.root)
        parts=json.loads(requests[0].content)['messages'][1]['content']
        self.assertEqual(json.loads(parts[0]['text'])['images'],[{'asset_id':ASSET}])
        self.assertEqual(parts[1],{'type':'image_url','image_url':{'url':'data:image/png;base64,'+base64.b64encode(PNG).decode()}})
        self.assertEqual(metadata['image_assets'],[ASSET]);self.assertEqual(metadata['missing_images'],0)
        self.assertEqual(result['image_evidence'],value['image_evidence'])

    def test_missing_and_corrupt_files_are_not_claimed_as_seen_or_fetched_from_the_website(self):
        for content in (None,b'corrupt'):
            with self.subTest(content=content):
                target=self.directory/ASSET
                if content is None:target.unlink(missing_ok=True)
                else:target.write_bytes(content)
                with patch.object(engine,'generate_json',return_value=judgement(self.source)|{'needs_review':False}) as generate:
                    result,metadata=engine.assess(self.source,INSTRUCTION,root=self.root)
                self.assertEqual(generate.call_args.kwargs['images'],[])
                actual=json.loads(generate.call_args.args[1]);self.assertEqual(actual['images'],[])
                self.assertEqual(metadata['missing_images'],1);self.assertFalse(result['needs_review'])
                self.assertEqual(metadata['image_assets'],[])

    def test_invalid_identifiers_unsupported_files_and_size_bounds_are_handled_before_transport(self):
        with self.assertRaises(AIError):images.prepare(self.source|{'images':[{'asset_id':'../private.png'}]},self.root)
        with patch.object(images,'MAX_TOTAL_BYTES',1),self.assertRaises(AIError):images.prepare(self.source,self.root)
        avif=b'unsupported-image';asset=hashlib.sha256(avif).hexdigest()+'.avif';(self.directory/asset).write_bytes(avif)
        actual,parts,missing=images.prepare({'images':[{'asset_id':asset}]},self.root)
        self.assertEqual(parts,[]);self.assertEqual(len(missing),1);self.assertEqual(actual['images'],[])
        with patch.object(images,'MAX_IMAGE_BYTES',1):
            self.assertEqual(images.prepare(self.source,self.root)[1],[])
        for data,mime in ((b'\xff\xd8\xff','image/jpeg'),(b'GIF89a','image/gif'),(b'RIFF0000WEBP','image/webp')):
            self.assertEqual(images.image_mime(data),mime)
        duplicate=self.source|{'images':[{'asset_id':ASSET},{'asset_id':ASSET}]}
        self.assertEqual(len(images.prepare(duplicate,self.root)[1]),1)

    def test_incompatible_official_model_fails_instead_of_silently_dropping_the_image(self):
        config=Settings(_env_file=None,deepseek_base_url='https://api.deepseek.com',deepseek_model='deepseek-v4-pro')
        with patch.object(engine,'current_config',return_value=config),patch.object(engine,'generate_json') as generate,self.assertRaises(AIError):
            engine.assess(self.source,INSTRUCTION,root=self.root)
        generate.assert_not_called()

    def test_rate_limit_is_returned_to_the_scheduler_without_an_internal_retry_loop(self):
        real=httpx.Client;requests=[]
        config=Settings(_env_file=None,ai_settings_path='',deepseek_api_key='fixture',deepseek_base_url='https://api.deepseek.com',deepseek_model='deepseek-flash')
        def handle(request):requests.append(request);return httpx.Response(429,json={'error':'limit'})
        with patch.object(engine,'current_config',return_value=config),patch('app.ai_client.httpx.Client',side_effect=lambda **kw:real(transport=httpx.MockTransport(handle),**kw)),self.assertRaises(AIError) as error:
            engine.assess(self.source,INSTRUCTION,root=self.root)
        self.assertEqual(len(requests),1);self.assertEqual(error.exception.status_code,429)
