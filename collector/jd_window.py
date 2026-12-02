"""Keep only the dedicated Chrome renderable without activating or raising it."""


def ensure_background_window(pid):
    import ctypes
    from ctypes import wintypes
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsIconic.argtypes = [wintypes.HWND]
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.SetWindowPos.argtypes = [wintypes.HWND,wintypes.HWND,ctypes.c_int,ctypes.c_int,
                                 ctypes.c_int,ctypes.c_int,wintypes.UINT]
    foreground = user.GetForegroundWindow()
    restored = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def visit(handle, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, ctypes.byref(owner))
        if owner.value != pid or not user.IsWindowVisible(handle) or not user.IsIconic(handle):
            return True
        # Put the minimized window at the bottom before restoring it. SW_SHOWNOACTIVATE
        # and SWP_NOACTIVATE preserve the user's foreground and keyboard focus.
        flags = 0x0001 | 0x0002 | 0x0010  # NOMOVE, NOSIZE, NOACTIVATE
        user.SetWindowPos(handle, 1, 0, 0, 0, 0, flags)  # HWND_BOTTOM
        user.ShowWindow(handle, 4)  # SW_SHOWNOACTIVATE, never SW_RESTORE
        user.SetWindowPos(handle, 1, 0, 0, 0, 0, flags)
        restored.append(int(handle))
        return True

    user.EnumWindows(visit,0)
    if user.GetForegroundWindow() != foreground:
        raise RuntimeError('foreground_changed_during_background_restore')
    return len(restored)
