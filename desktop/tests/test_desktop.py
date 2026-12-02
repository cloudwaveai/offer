import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from desktop import state


class DesktopStateTest(unittest.TestCase):
    def test_closing_process_group_reaps_background_worker(self):
        from desktop.processes import ProcessGroup
        group = ProcessGroup()
        worker = subprocess.Popen([sys.executable, "-I", "-c", "import time;time.sleep(30)"],
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            group.add(worker)
            group.close()
            worker.wait(timeout=5)
            self.assertIsNotNone(worker.poll())
        finally:
            group.close()
            if worker.poll() is None:
                worker.kill()
            worker.wait()

    def test_secrets_and_database_directory_are_stable(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"OFFER_DESKTOP_DATA": temporary,'DB_PASSWORD':'state-test-password'}):
            first = state.initialize()
            self.assertEqual(first, state.initialize())
            runtime = state.create_runtime()
            self.assertIsNone(runtime['recruit_port'])
            self.assertIsNone(runtime['company_port'])
            self.assertEqual(runtime['browser_transport'],'electron-native')
            env = state.worker_environment()
            self.assertEqual(env["SQLITE_PATH"], '')
            self.assertEqual(env['OFFER_DATABASE_MODE'],'mysql')
            self.assertTrue(env['DB_NAME'])
            self.assertEqual(env["COLLECTOR_EMBEDDED_BROWSER"], "1")
            self.assertTrue(env.get('DB_PASSWORD')=='state-test-password','MySQL credentials must reach owned backend workers')
            with patch.dict(os.environ, {'OFFER_BAIDU_PORT':'50112','OFFER_WEIBO_PORT':'50111'}):
                native_runtime=state.create_runtime()
                self.assertNotIn('baidu',native_runtime['platform_ports'])
                self.assertEqual(native_runtime['platform_ports'],{})

    def test_existing_database_never_gets_new_encryption_keys(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"OFFER_DESKTOP_DATA": temporary}):
            (Path(temporary) / "offer.sqlite3").touch()
            with self.assertRaisesRegex(RuntimeError, "加密配置缺失"):
                state.initialize()
            self.assertFalse((Path(temporary) / "settings.json").exists())

    def test_complete_backend_offline_without_native_windows(self):
        with tempfile.TemporaryDirectory() as temporary:
            env = dict(os.environ, OFFER_DESKTOP_DATA=temporary, PYTHONIOENCODING="utf-8",OFFER_DATABASE_MODE='sqlite')
            result = subprocess.run([sys.executable, str(ROOT / "desktop" / "main.py"), "--self-test"],
                                    env=env, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace") +
                             result.stdout.decode("utf-8", errors="replace"))
            self.assertIn(b'"ok": true', result.stdout)


if __name__ == "__main__":
    unittest.main()
