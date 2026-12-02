import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from desktop.media_assets import archive_media, asset_response
from desktop.media_store import MediaStore
from desktop.media_api import create_router

PNG = bytes.fromhex('89504e470d0a1a0a') + b'local-image-fixture'
ASSET = hashlib.sha256(PNG).hexdigest() + '.png'


class MediaAssetTest(unittest.TestCase):
    def test_visible_picture_fallback_keeps_actual_source_and_does_not_repeat_a_successful_response(self):
        calls=[]
        async def command(args):
            calls.append(args)
            if args.get('image_post_id'):
                return {'preview':{'status':'saved','asset_id':ASSET,'mime':'image/png','byte_length':len(PNG),
                    'capture_mode':'visible_image_region','received_url':'https://wx2.sinaimg.cn/orj360/abcdef0123456789abcdef.jpg'}}
            return {'items':[{'url':url,'status':'not_received','reason':'not_observed'} for url in args['urls']]}
        row={'platform_id':'123','media':[{'kind':'image','urls':['https://wx1.sinaimg.cn/orj480/abcdef0123456789abcdef.jpg']} ]}
        asyncio.run(archive_media([row],command))
        self.assertEqual(row['media'][0]['capture_mode'],'visible_image_region')
        self.assertEqual(row['media'][0]['received_url'],'https://wx2.sinaimg.cn/orj360/abcdef0123456789abcdef.jpg')
        self.assertEqual(row['media'][0]['reason'],'')
        self.assertEqual(len(calls),2)
        asyncio.run(archive_media([row],command));self.assertEqual(len(calls),2)

    def test_local_completion_budget_does_not_start_more_commands_after_expiry(self):
        calls=[]
        async def command(args):
            calls.append(args);return {'items':[]}
        rows=[{'platform_id':str(n),'media':[{'kind':'image','urls':['https://wx1.sinaimg.cn/a.png']}]} for n in range(10)]
        asyncio.run(archive_media(rows,command,allow_capture=lambda:len(calls)<1))
        self.assertEqual(len(calls),1)

    def test_association_uses_only_observed_responses_and_preserves_order_and_missing_status(self):
        calls = []
        async def command(args):
            calls.append(args)
            return {'items':[{'url':url, 'status':'saved', 'asset_id':ASSET, 'mime':'image/png', 'byte_length':len(PNG)}
                             for url in args['urls'] if url.endswith('/a.png')]}
        rows = [{'platform_id':'123','content':'原文','media':[
            {'kind':'image','order':0,'urls':['https://wx1.sinaimg.cn/a.png','https://wx1.sinaimg.cn/large/a.png']},
            {'kind':'image','order':1,'urls':['https://wx1.sinaimg.cn/b.png']}]}]
        asyncio.run(archive_media(rows,command))
        self.assertEqual(rows[0]['media'][0]['asset_id'], ASSET)
        self.assertEqual(rows[0]['media'][1]['status'], 'not_received')
        self.assertEqual(rows[0]['content'], '原文')
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[1],{'urls':['https://wx1.sinaimg.cn/b.png'],'image_post_id':'123'})

    def test_failed_local_channel_keeps_text_and_never_retries_or_requests_a_video_stream(self):
        calls=[]
        async def command(args): calls.append(args); raise TimeoutError()
        rows=[{'platform_id':'123','content':'已保存正文','media':[{'kind':'image','urls':['https://wx1.sinaimg.cn/a.png']}]}]
        asyncio.run(archive_media(rows,command))
        self.assertEqual(rows[0]['content'],'已保存正文')
        self.assertEqual(rows[0]['media'][0]['status'],'not_received')
        self.assertEqual(len(calls),1)

    def test_large_reference_lists_are_bounded_by_encoded_command_size(self):
        calls=[]
        async def command(args): calls.append(args); return {'items':[]}
        rows=[{'media':[{'kind':'image','urls':['https://wx1.sinaimg.cn/'+str(i)+'界'*300+'.png']} for i in range(30)]}]
        asyncio.run(archive_media(rows,command))
        self.assertGreater(len(calls),1)
        self.assertTrue(all(len(json.dumps(args,ensure_ascii=False).encode())<6000 for args in calls))

    def test_video_is_a_static_preview_only_and_can_use_an_already_visible_frame(self):
        async def command(args):
            return {'items':[], 'preview':{'status':'saved','asset_id':ASSET,'mime':'image/png',
                                            'byte_length':len(PNG),'capture_mode':'visible_video_frame'}}
        rows=[{'platform_id':'123','media':[{'kind':'video_preview','urls':[]}]}]
        asyncio.run(archive_media(rows,command))
        self.assertEqual(rows[0]['media'][0]['asset_id'],ASSET)
        self.assertEqual(rows[0]['media'][0]['capture_mode'],'visible_video_frame')

    def test_local_api_authenticates_checks_post_attachment_and_refuses_corrupt_or_unlinked_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); media=root/'media-assets';media.mkdir();(media/ASSET).write_bytes(PNG)
            store=MediaStore(root/'media.sqlite3')
            task=store.enqueue('weibo','关键词',{'strict_entity':False});store.claim()
            row={'platform_id':'123','content':'正文','source_url':'https://m.weibo.cn/detail/123',
                 'media':[{'kind':'image','urls':['https://wx1.sinaimg.cn/a.png'],'status':'saved','asset_id':ASSET}]}
            store.ingest(task['id'],[row]);store.finish(task['id'],'done')
            post=store.posts('weibo')['items'][0]
            # A later observation with an unloaded image retains the original local copy.
            task=store.enqueue('weibo','关键词',{'strict_entity':False});store.claim()
            store.ingest(task['id'],[{**row,'media':[{'kind':'image','urls':row['media'][0]['urls'],'status':'not_received'}]}])
            reopened=MediaStore(root/'media.sqlite3')
            self.assertEqual(reopened.post(post['id'])['data']['media'][0]['asset_id'],ASSET)
            def member(authorization:str=Header('')):
                if authorization!='Bearer member':raise HTTPException(401)
            app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
            app.include_router(create_router(member,lambda:reopened))
            with patch('desktop.media_assets.state.data_root',return_value=root),TestClient(app) as client:
                url=f"/api/desktop/media/posts/{post['id']}/assets/{ASSET}"
                self.assertEqual(client.get(url).status_code,401)
                client.headers['Authorization']='Bearer member'
                response=client.get(url)
                self.assertEqual(response.content,PNG)
                self.assertEqual(response.headers['content-type'],'image/png')
                self.assertEqual(response.headers['x-content-type-options'],'nosniff')
                self.assertEqual(client.get(url.replace(ASSET,'0'*64+'.png')).status_code,404)
                self.assertEqual(client.get(url.replace(str(post['id']), '999',1)).status_code,404)
                (media/ASSET).write_bytes(b'corrupt')
                self.assertEqual(client.get(url).status_code,404)
            with self.assertRaises(HTTPException):asset_response(reopened.post(post['id']),'../settings.json',media)

    def test_image_only_post_is_not_discarded_or_merged_with_other_image_only_posts(self):
        with tempfile.TemporaryDirectory() as folder:
            store=MediaStore(Path(folder)/'media.sqlite3')
            task=store.enqueue('weibo','关键词',{'strict_entity':False});store.claim()
            for pid in ('1','2'):
                store.ingest(task['id'],[{'platform_id':pid,'content':'','source_url':'https://m.weibo.cn/detail/'+pid,
                                         'media':[{'kind':'image','urls':['https://wx1.sinaimg.cn/'+pid+'.png']}]}])
            self.assertEqual(store.posts('weibo')['total'],2)


class MySQLMediaAssetTest(unittest.TestCase):
    def test_local_asset_reference_survives_real_mysql_reopen_and_repeat_collection(self):
        from desktop.tests.mysql_fixture import databases
        config=databases(self)
        with tempfile.TemporaryDirectory() as folder:
            store=MediaStore(Path(folder)/'unused.sqlite3',mysql_config=config)
            task=store.enqueue('weibo','图片持久化测试',{'strict_entity':False});store.claim()
            record={'platform_id':'asset-123','content':'仅位于本次独占测试库的正文',
                    'source_url':'https://m.weibo.cn/detail/123',
                    'media':[{'kind':'image','urls':['https://wx1.sinaimg.cn/a.png'],
                              'status':'saved','asset_id':ASSET,'mime':'image/png','byte_length':len(PNG)}]}
            store.ingest(task['id'],[record]);store.finish(task['id'],'done')
            task=store.enqueue('weibo','图片持久化测试',{'strict_entity':False});store.claim()
            store.ingest(task['id'],[{**record,'media':[{'kind':'image','urls':record['media'][0]['urls'],'status':'not_received'}]}])
            reopened=MediaStore(Path(folder)/'unused.sqlite3',mysql_config=config)
            self.assertEqual(reopened.posts('weibo')['total'],1)
            post=reopened.post(reopened.posts('weibo')['items'][0]['id'])
            self.assertEqual(post['data']['media'][0]['asset_id'],ASSET)
            self.assertEqual(post['data']['media'][0]['status'],'saved')
