"""采集前登录校验相关测试:后端未登录告警去重 + 节点登录判据纯函数。

不访问飞书/浏览器:告警发送用 monkeypatch 拦截,只验证"发没发/发几次"。
"""
import time
import unittest
from unittest import mock


class LoginAlertDedupTest(unittest.TestCase):
    """后端 _alert_login_once:同节点 30 分钟内只发一次飞书告警。"""

    def setUp(self):
        from app import main
        self.main = main
        # 每个用例清空去重字典,互不影响
        main._LOGIN_ALERT_TS.clear()

    def test_first_alert_sends(self):
        # 第一次未登录回报:应发告警
        with mock.patch("app.feishu_bot.broadcast_to_all_chats") as m:
            self.main._alert_login_once("node-a", "[未登录] 招聘号未登录")
            self.assertEqual(m.call_count, 1)

    def test_second_within_window_suppressed(self):
        # 窗口内第二次:静默不发(防刷屏)
        with mock.patch("app.feishu_bot.broadcast_to_all_chats") as m:
            self.main._alert_login_once("node-a", "x")
            self.main._alert_login_once("node-a", "x")
            self.assertEqual(m.call_count, 1)

    def test_after_window_sends_again(self):
        # 超过窗口:再次告警。手动把上次时间戳拨到窗口之前模拟"过了30分钟"
        with mock.patch("app.feishu_bot.broadcast_to_all_chats") as m:
            self.main._alert_login_once("node-a", "x")
            self.main._LOGIN_ALERT_TS["node-a"] = (
                time.monotonic() - self.main._LOGIN_ALERT_WINDOW_SEC - 1)
            self.main._alert_login_once("node-a", "x")
            self.assertEqual(m.call_count, 2)

    def test_different_nodes_independent(self):
        # 不同节点各自独立,互不去重
        with mock.patch("app.feishu_bot.broadcast_to_all_chats") as m:
            self.main._alert_login_once("node-a", "x")
            self.main._alert_login_once("node-b", "x")
            self.assertEqual(m.call_count, 2)


if __name__ == "__main__":
    unittest.main()
