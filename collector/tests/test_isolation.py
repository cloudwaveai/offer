"""只验证本地解析、配置和页面选择，不连接或启动真实浏览器。"""
import asyncio
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from crawler import bosscompany_eval as parser
from crawler import cdp
from crawler.config import Settings
from crawler import launcher


HAS_V8 = importlib.util.find_spec("py_mini_racer") is not None


class ParserIsolationTest(unittest.TestCase):
    @unittest.skipUnless(HAS_V8, "需要采集器现有依赖 py_mini_racer")
    def test_real_worker_restores_unicode_and_does_not_expose_host_apis(self):
        expression = """(function(){return {data:[{
            name:'测试企业', count:3, file:typeof require,
            network:typeof fetch, browser:typeof window, node:typeof process
        }]};}())"""
        result = parser.data0_from_html(
            "<script>window.__BOSSCOMPANY__=" + expression + ";</script>")
        self.assertEqual(result, {
            "name": "测试企业", "count": 3, "file": "undefined",
            "network": "undefined", "browser": "undefined", "node": "undefined",
        })

    @unittest.skipUnless(HAS_V8, "需要采集器现有依赖 py_mini_racer")
    def test_infinite_loop_is_interrupted_and_next_parse_succeeds(self):
        started = time.monotonic()
        self.assertIsNone(parser.eval_data0("(function(){while(true){};}())"))
        self.assertLess(time.monotonic() - started, parser.WORKER_TIMEOUT_SECONDS + 2)
        self.assertEqual(parser.eval_data0("({data:[{alive:true}]})"), {"alive": True})

    @unittest.skipUnless(HAS_V8, "需要采集器现有依赖 py_mini_racer")
    def test_v8_memory_limit_contains_allocation_failure(self):
        expression = "(function(){var a=[];while(true){a.push(new Array(100000).fill(123));}}())"
        command = parser._worker_command()
        result = subprocess.run(command, input=expression.encode(), capture_output=True, timeout=10)
        # V8 可能抛内存异常，也可能直接终止子进程，两者都不能影响父进程。
        if result.returncode == 0:
            response = json.loads(result.stdout)
            self.assertFalse(response["ok"])
            self.assertEqual(response["error"], "JSOOMException")
        self.assertEqual(parser.eval_data0("({data:[{alive:true}]})"), {"alive": True})

    def test_parent_timeout_kills_and_reaps_worker(self):
        command = [sys.executable, "-I", "-c", "import time; time.sleep(30)"]
        created = []
        real_popen = subprocess.Popen

        def start_worker(*args, **kwargs):
            worker = real_popen(*args, **kwargs)
            created.append(worker)
            return worker

        with patch.object(parser, "_worker_command", return_value=command), \
                patch.object(parser, "WORKER_TIMEOUT_SECONDS", 0.2), \
                patch.object(parser.subprocess, "Popen", side_effect=start_worker):
            self.assertIsNone(parser.eval_data0("({data:[{}]})"))
        self.assertIsNotNone(created[0].poll())
        self.assertTrue(created[0].stdin.closed)
        self.assertTrue(created[0].stdout.closed)

    def test_crash_and_invalid_output_return_none(self):
        for script in ("import os;os._exit(3)", "print('invalid-json')"):
            with self.subTest(script=script), patch.object(
                    parser, "_worker_command", return_value=[sys.executable, "-I", "-c", script]):
                self.assertIsNone(parser.eval_data0("({data:[{}]})"))

    @unittest.skipUnless(HAS_V8, "需要采集器现有依赖 py_mini_racer")
    def test_malformed_and_non_object_data_are_rejected(self):
        for expression in ("(invalid javascript)", "({data:[null]})", "({data:[[1,2]]})"):
            with self.subTest(expression=expression):
                self.assertIsNone(parser.eval_data0(expression))

    def test_large_input_is_rejected_before_starting_worker(self):
        with patch.object(parser.subprocess, "Popen") as start:
            self.assertIsNone(parser.eval_data0("x" * (parser.MAX_INPUT_BYTES + 1)))
            start.assert_not_called()

    def test_frozen_command_reuses_executable(self):
        with patch.object(sys, "frozen", True, create=True):
            self.assertEqual(parser._worker_command(), [sys.executable, parser.WORKER_FLAG])

    def test_worker_import_does_not_load_browser_or_node_configuration(self):
        script = (
            "import sys;sys.path.insert(0,sys.argv[1]);"
            "import crawler.bosscompany_worker;"
            "assert 'crawler.config' not in sys.modules;"
            "assert 'crawler.browser' not in sys.modules;"
            "assert 'httpx' not in sys.modules"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", script, str(Path(__file__).resolve().parents[1])],
            capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))


class BrowserIsolationTest(unittest.TestCase):
    def test_embedded_company_reuses_registered_view_without_closing_it(self):
        from company_collect import _Conn
        from crawler.electron_transport import ElectronConnection
        from crawler import config

        async def verify():
            transport = ElectronConnection('company')
            transport.lease = 'owned-lease'
            connection = _Conn(transport)
            connection.cmd = AsyncMock(return_value={'result': {}})
            with patch.object(config.settings, "embedded_browser", True):
                self.assertTrue(await connection.open_tab())
                await connection.close_tab()
            self.assertEqual(connection.target_id, "native:company")
            commands = [call.args[0] for call in connection.cmd.call_args_list]
            self.assertEqual(commands, ["Network.enable", "DOM.enable"])

        asyncio.run(verify())

    def test_cdp_commands_cannot_execute_script_or_touch_unowned_tabs(self):
        from crawler.safe_session import SafeSession
        from company_collect import _Conn

        async def verify():
            session = SafeSession("search-tab", lambda url: True, lambda url, body: None)
            session._session_id = "session"
            session._ws = AsyncMock()
            for command in ("Runtime.enable", "Runtime.evaluate", "Page.navigate", "Fetch.enable"):
                with self.subTest(command=command), self.assertRaises(ValueError):
                    await session._session_cmd(command)
            session._ws.send.assert_not_called()

            connection = _Conn(AsyncMock())
            connection.target_id = "owned-tab"
            connection.session_id = "owned-session"
            for command, params, page_command in (
                ("Runtime.evaluate", {}, True),
                ("Target.closeTarget", {"targetId": "user-tab"}, False),
                ("Target.attachToTarget", {"targetId": "user-tab"}, False),
                ("Page.navigate", {"url": "https://example.com/"}, True),
            ):
                with self.subTest(command=command), self.assertRaises(ValueError):
                    await connection.cmd(command, params, use_session=page_command)
            connection.ws.send.assert_not_called()

        asyncio.run(verify())

    def test_instance_lock_excludes_other_process_and_releases(self):
        from crawler.instance_lock import InstanceLock
        lock = InstanceLock("offer-isolation-test-" + uuid.uuid4().hex + ".lock")
        script = (
            "import sys;sys.path.insert(0,sys.argv[1]);"
            "from crawler.instance_lock import InstanceLock;"
            "lock=InstanceLock(sys.argv[2]);print(int(lock.acquire()));lock.release()"
        )
        command = [sys.executable, "-I", "-c", script,
                   str(Path(__file__).resolve().parents[1]), Path(lock.path).name]
        try:
            self.assertTrue(lock.acquire())
            blocked = subprocess.run(command, capture_output=True, timeout=10)
            self.assertEqual(blocked.returncode, 0, blocked.stderr)
            self.assertEqual(blocked.stdout.strip(), b"0")
            lock.release()
            acquired = subprocess.run(command, capture_output=True, timeout=10)
            self.assertEqual(acquired.returncode, 0, acquired.stderr)
            self.assertEqual(acquired.stdout.strip(), b"1")
        finally:
            lock.release()
            Path(lock.path).unlink(missing_ok=True)

    def test_profiles_and_ports_cannot_be_shared(self):
        for chrome in (
            {"cdp_port": 9222, "company_cdp_port": 9222},
            {"cdp_port": 0},
            {"company_cdp_port": 65536},
            {"user_data_dir": "./same", "company_user_data_dir": "./same/../same"},
        ):
            with self.subTest(chrome=chrome), self.assertRaises(ValueError):
                Settings({"chrome": chrome})

    def test_company_launcher_uses_configured_profile_and_port(self):
        config = Settings({"chrome": {"company_cdp_port": 9333}})
        with patch.object(launcher, "settings", config), \
                patch.object(launcher, "find_chrome", return_value="chrome.exe"), \
                patch.object(launcher.os, "makedirs"), \
                patch.object(launcher.subprocess, "Popen") as start:
            self.assertTrue(launcher.launch_chrome("company")[0])
        arguments = start.call_args.args[0]
        self.assertIn("--remote-debugging-port=9333", arguments)
        self.assertIn("--remote-debugging-address=127.0.0.1", arguments)
        self.assertIn("--user-data-dir=" + config.company_browser_user_data_dir, arguments)
        self.assertNotIn("--user-data-dir=" + config.browser_user_data_dir, arguments)
        self.assertEqual(config.company_cdp_endpoint, "http://127.0.0.1:9333")

    def test_search_selection_rejects_unrelated_and_misleading_urls(self):
        with patch.object(cdp.settings, "search_url", "https://www.zhipin.com/web/chat/search"):
            self.assertTrue(cdp.is_search_page("https://www.zhipin.com/web/chat/search?x=1"))
            for url in (
                "https://www.zhipin.com/gongsi/123.html",
                "https://www.zhipin.com/web/chat/index",
                "https://www.zhipin.com/web/chat/search-other",
                "https://example.com/?next=zhipin.com/web/chat/search",
                "https://www.zhipin.com.example.com/web/chat/search",
                "https://www.zhipin.com:invalid/web/chat/search",
            ):
                with self.subTest(url=url):
                    self.assertFalse(cdp.is_search_page(url))

    def test_automatic_search_refuses_to_operate_company_page(self):
        from crawler import crawler
        company_page = [{"id": "company", "url": "https://www.zhipin.com/gongsi/123.html"}]
        with patch.object(cdp, "is_browser_alive", new=AsyncMock(return_value=True)), \
                patch.object(cdp, "list_page_targets", new=AsyncMock(return_value=company_page)), \
                patch("crawler.browser.tracer"), \
                patch("crawler.browser.SafeSession") as attach:
            with self.assertRaisesRegex(RuntimeError, "搜索页"):
                asyncio.run(crawler.search_collect_safe("Python", {}, 1))
            attach.assert_not_called()


if __name__ == "__main__":
    unittest.main()
