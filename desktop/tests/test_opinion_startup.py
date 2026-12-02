import unittest
from unittest.mock import Mock,patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from desktop.server import run_server


class OpinionStartupTest(unittest.TestCase):
    def test_production_entry_wires_runner_to_the_actual_fastapi_lifecycle(self):
        application=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        runner=Mock()
        def serve(app,**options):
            self.assertIs(app,application)
            self.assertEqual(options['host'],'127.0.0.1')
            self.assertEqual(options['port'],54321)
            with TestClient(app):runner.start.assert_called_once_with()
            runner.stop.assert_called_once_with()
        with patch('desktop.server.create_application',return_value=application),\
             patch('desktop.media_store.MediaStore',return_value=object()),\
             patch('desktop.opinion.runner.OpinionRunner',return_value=runner),\
             patch('desktop.server.state.read_json',return_value={'server_port':54321}),\
             patch('uvicorn.run',side_effect=serve):
            run_server()
