import ctypes
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from jd_window import ensure_background_window


@unittest.skipUnless(sys.platform=='win32','Windows window handling')
class BackgroundWindowTest(unittest.TestCase):
    def fake(self, owner=42, minimized=True):
        user=Mock()
        user.GetForegroundWindow.return_value=999
        user.EnumWindows.side_effect=lambda cb,arg: cb(1234,arg)
        def set_pid(handle,pointer):pointer._obj.value=owner
        user.GetWindowThreadProcessId.side_effect=set_pid
        user.IsWindowVisible.return_value=True
        user.IsIconic.return_value=minimized
        return user

    def test_restore_stays_at_bottom_and_never_activates(self):
        user=self.fake()
        with patch.object(ctypes.windll,'user32',user):
            self.assertEqual(ensure_background_window(42),1)
        user.ShowWindow.assert_called_once_with(1234,4)
        self.assertEqual(user.SetWindowPos.call_count,2)
        for call in user.SetWindowPos.call_args_list:
            self.assertEqual(call.args[1],1)
            self.assertTrue(call.args[-1]&0x10)
        user.SetForegroundWindow.assert_not_called()
        user.SetActiveWindow.assert_not_called()

    def test_other_apps_are_untouched(self):
        user=self.fake(owner=99)
        with patch.object(ctypes.windll,'user32',user):ensure_background_window(42)
        user.ShowWindow.assert_not_called();user.SetWindowPos.assert_not_called()

    def test_normal_background_window_is_untouched(self):
        user=self.fake(minimized=False)
        with patch.object(ctypes.windll,'user32',user):ensure_background_window(42)
        user.ShowWindow.assert_not_called();user.SetWindowPos.assert_not_called()
