import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from desktop import state
from desktop.supervisor import CommandInbox, Workers


class SupervisorTest(unittest.TestCase):
    def test_inbox_shutdown_and_eof_cancel_without_waiting_for_commands(self):
        inbox = CommandInbox(io.StringIO('{"action":"ping","id":"1"}\n{"action":"shutdown"}\n'))
        self.assertTrue(inbox.closed.wait(1))
        self.assertEqual(inbox.receive(0)["id"], "1")
        self.assertIsNone(inbox.receive(0))
        eof = CommandInbox(io.StringIO(""))
        self.assertTrue(eof.closed.wait(1))

    def test_dead_collector_is_reported_once_without_stopping_other_workers(self):
        events = Mock()
        workers = Workers(Mock(), Mock(), {}, events)
        workers.processes = {"backend": Mock(), "recruit": Mock(), "company": Mock()}
        workers.processes["backend"].poll.return_value = None
        workers.processes["recruit"].poll.return_value = None
        workers.processes["company"].poll.return_value = 1
        workers.check()
        workers.check()
        events.assert_called_once()
        self.assertEqual(events.call_args.kwargs["role"], "company")
        workers.processes["backend"].poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "后端退出"):
            workers.check()

    def test_workers_receive_distinct_roles_and_keep_existing_environment(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"OFFER_DESKTOP_DATA": temporary}):
            launch = Mock()
            workers = Workers(launch, Mock(), {"SHARED": "value"}, Mock())
            try:
                for role in state.WORKER_ROLES:
                    workers.start(role)
                environments = [call.args[1] for call in launch.call_args_list]
                self.assertEqual([env["OFFER_WORKER_ROLE"] for env in environments], list(state.WORKER_ROLES))
                self.assertTrue(all(env["SHARED"] == "value" for env in environments))
                self.assertEqual(workers.environment, {"SHARED": "value"})
            finally:
                for log in workers.logs:
                    log.close()

    def test_config_refresh_observes_saved_ocr_address(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"OFFER_DESKTOP_DATA": temporary}):
            config = state.initialize()
            settings = Mock()
            state.refresh_collector_settings(settings)
            self.assertEqual(settings.ocr_service_url, config["ocr_service_url"])
            config["ocr_service_url"] = "http://127.0.0.1:8099"
            state.write_json(Path(temporary) / "settings.json", config)
            state.refresh_collector_settings(settings)
            self.assertEqual(settings.ocr_service_url, config["ocr_service_url"])


if __name__ == "__main__":
    unittest.main()
