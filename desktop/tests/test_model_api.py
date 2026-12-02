from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'backend'))
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from desktop import state
from desktop.model_settings import ModelSettings
from desktop.model_api import create_router


class ModelAPITest(unittest.TestCase):
    def test_authenticated_crud_paging_switch_and_secret_masking(self):
        with tempfile.TemporaryDirectory(prefix='offer-model-api-') as directory:
            path=Path(directory)/'settings.json'; state.write_json(path,{})
            store=ModelSettings(path)
            def member(authorization: str = Header('')):
                if authorization != 'Bearer member': raise HTTPException(401)
            app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
            app.include_router(create_router(member,store))
            with TestClient(app) as client:
                base='/api/desktop/ai-models'
                for method,url in [('GET',base),('POST',base),('PUT',base+'/x'),('DELETE',base+'/x'),('POST',base+'/x/activate')]:
                    self.assertEqual(client.request(method,url,json={}).status_code,401)
                self.assertNotIn('ai_models',state.read_json(path))
                client.headers['Authorization']='Bearer member'
                body=dict(name='配置',protocol='openai',base_url='https://ai.example/v1',model='model',api_key='api-secret',max_tokens=512000,timeout=120)
                items=[]
                for index in range(6):
                    response=client.post(base,json={**body,'name':f'配置{index}'})
                    self.assertEqual(response.status_code,200,response.text); items.append(response.json())
                page=client.get(base,params={'page':2,'page_size':5}).json()
                self.assertEqual((page['total'],page['page'],len(page['items'])),(6,2,1))
                self.assertEqual(page['items'][0]['id'],items[-1]['id'])
                self.assertNotIn('api-secret',str(page)); self.assertNotIn('api_key',str(page))
                self.assertEqual(client.post(base+'/'+items[-1]['id']+'/activate').status_code,200)
                self.assertEqual(state.read_json(path)['deepseek_api_key'],'api-secret')
                updated=client.put(base+'/'+items[-1]['id'],json={**body,'name':'改名','api_key':''}).json()
                self.assertTrue(updated['is_active']);self.assertTrue(updated['key_set'])
                self.assertEqual(client.delete(base+'/'+items[-1]['id']).status_code,200)
                self.assertEqual(client.get(base,params={'page':2,'page_size':5}).json()['page'],1)
                self.assertEqual(client.post(base+'/absent/activate').status_code,404)
                for changes in [{'protocol':'other'},{'max_tokens':1000001},{'name':''},{'secret_key':'no'}]:
                    self.assertEqual(client.post(base,json={**body,**changes}).status_code,422)
                self.assertEqual(client.get(base,params={'page_size':7}).status_code,422)


if __name__ == '__main__': unittest.main()
