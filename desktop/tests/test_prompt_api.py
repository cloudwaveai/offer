from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT/'backend')]
from app.ai_prompts import PromptLibrary
from desktop.prompt_api import create_router
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient


class PromptAPITest(unittest.TestCase):
    def test_pagination_keeps_bindings_and_total_and_clamps_after_deletion(self):
        with tempfile.TemporaryDirectory(prefix='offer-prompt-pages-') as directory:
            store=PromptLibrary(Path(directory)/'ai-prompts.json')
            rows=[store.save(f'提示词{index}','resume_summary',f'要求{index}') for index in range(11)]
            store.bind('resume_summary',rows[0]['id'])
            app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
            app.include_router(create_router(lambda:'member',lambda:store))
            with TestClient(app) as client:
                base='/api/desktop/ai-prompts'
                response=client.get(base,params={'page':3,'page_size':5}).json()
                self.assertEqual((response['total'],response['page'],len(response['items'])),(11,3,1))
                self.assertEqual(response['items'][0]['id'],rows[-1]['id'])
                self.assertEqual(response['bindings'],{'resume_summary':rows[0]['id']})
                store.delete(rows[-1]['id'])
                self.assertEqual(client.get(base,params={'page':3,'page_size':5}).json()['page'],2)
                self.assertEqual(len(client.get(base).json()['items']),10)
                self.assertEqual(client.get(base,params={'page_size':7}).status_code,422)

    def test_authenticated_crud_and_binding_survive_reopen_and_never_reset_corrupt_file(self):
        with tempfile.TemporaryDirectory(prefix='offer-prompts-') as directory:
            path = Path(directory)/'ai-prompts.json'
            def member(authorization: str = Header('')):
                if authorization != 'Bearer member': raise HTTPException(401)
            app = FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
            app.include_router(create_router(member,lambda:PromptLibrary(path)))
            with TestClient(app) as client:
                base='/api/desktop/ai-prompts'
                for method, url in [('GET',base),('POST',base),('DELETE',base+'/id'),('PUT',base+'/bindings/resume_summary')]:
                    self.assertEqual(client.request(method,url,json={}).status_code,401)
                self.assertFalse(path.exists())
                client.headers['Authorization']='Bearer member'
                body={'name':'简历','scene':'resume_summary','content':'只保留技能'}
                item=client.post(base,json=body).json()
                self.assertEqual(client.put(base+'/bindings/resume_summary',json={'prompt_id':item['id']}).status_code,200)
                self.assertEqual(client.get(base).json()['bindings'],{'resume_summary':item['id']})
                self.assertEqual(PromptLibrary(path).resolve('resume_summary'),'只保留技能')
                self.assertEqual(client.put(base+'/'+item['id'],json={**body,'content':'保留岗位和时间'}).json()['content'],'保留岗位和时间')
                self.assertEqual(client.put(base+'/bindings/person_match',json={'prompt_id':item['id']}).status_code,409)
                self.assertEqual(client.post(base,json={**body,'content':'   '}).status_code,409)
                self.assertEqual(client.delete(base+'/'+item['id']).status_code,200)
                self.assertEqual(client.get(base).json()['items'],[])
                path.write_text('{broken',encoding='utf-8')
                self.assertEqual(client.get(base).status_code,409)
                self.assertEqual(client.post(base,json=body).status_code,409)
                self.assertEqual(path.read_text(encoding='utf-8'),'{broken')


if __name__ == '__main__': unittest.main()
