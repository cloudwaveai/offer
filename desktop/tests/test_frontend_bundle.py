import json
from pathlib import Path
import tempfile
import unittest

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from desktop.frontend_assets import frontend_response
from desktop.frontend_bundle import snapshot_frontend


class FrontendBundleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='offer-ui-test-')
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name)/'dist'
        self.cache = Path(self.temp.name)/'ui-bundles'
        (self.source/'assets').mkdir(parents=True)
        (self.source/'.vite').mkdir()
        self.build('old')

    def build(self, version):
        (self.source/'index.html').write_text(f'<html><head><script src="/assets/app-{version}.js"></script></head></html>')
        (self.source/'assets'/f'app-{version}.js').write_text(f'import("./people-{version}.js")')
        (self.source/'assets'/f'people-{version}.js').write_text('export default "'+version+'"')
        manifest={'index.html':{'file':f'assets/app-{version}.js','dynamicImports':['people']},
                  'people':{'file':f'assets/people-{version}.js'}}
        (self.source/'.vite/manifest.json').write_text(json.dumps(manifest))

    def test_running_bundle_keeps_its_lazy_page_after_source_is_rebuilt(self):
        pinned = snapshot_frontend(self.source,self.cache)
        self.build('new')
        (self.source/'assets/app-old.js').unlink()
        (self.source/'assets/people-old.js').unlink()
        app = FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        @app.get('/{path:path}')
        def assets(path:str,request:Request): return frontend_response(pinned,path,request)
        with TestClient(app) as client:
            response = client.get('/assets/people-old.js')
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.text,'export default "old"')
            self.assertIn('/assets/app-old.js',client.get('/boss/data').text)

    def test_missing_manifest_dependency_does_not_publish_an_incomplete_bundle(self):
        (self.source/'assets/people-old.js').unlink()
        with self.assertRaisesRegex(RuntimeError,'资源'):
            snapshot_frontend(self.source,self.cache)

    def test_owned_cache_is_bounded_but_unrelated_directories_are_preserved(self):
        unrelated = self.cache/'keep-user-files';unrelated.mkdir(parents=True)
        (unrelated/'keep.txt').write_text('keep')
        snapshots=[]
        for version in ['old','second','third']:
            self.build(version); snapshots.append(snapshot_frontend(self.source,self.cache))
        self.assertTrue(snapshots[-1].is_dir())
        self.assertFalse(snapshots[0].exists())
        self.assertEqual((unrelated/'keep.txt').read_text(),'keep')

    def test_reusing_and_repairing_an_owned_snapshot_keeps_the_same_bundle(self):
        first = snapshot_frontend(self.source,self.cache)
        self.assertEqual(snapshot_frontend(self.source,self.cache),first)
        (first/'assets/people-old.js').unlink()
        repaired = snapshot_frontend(self.source,self.cache)
        self.assertEqual(repaired,first)
        self.assertEqual((repaired/'assets/people-old.js').read_text(),'export default "old"')

    def test_a_damaged_snapshot_without_ownership_marker_is_not_deleted(self):
        first = snapshot_frontend(self.source,self.cache)
        (first/'.offer-ui-snapshot.json').write_text('{"unrelated":true}')
        (first/'assets/people-old.js').unlink()
        (first/'keep.txt').write_text('user content')
        with self.assertRaisesRegex(RuntimeError,'未知目录'):
            snapshot_frontend(self.source,self.cache)
        self.assertEqual((first/'keep.txt').read_text(),'user content')


if __name__ == '__main__': unittest.main()
