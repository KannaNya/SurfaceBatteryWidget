"""Opt-in live recovery check for this project's window only."""

import argparse
import ctypes
import json
import time

import win32con
import win32gui


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--exercise-recovery', action='store_true')
    args = parser.parse_args()
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    hwnd = win32gui.FindWindow('SurfaceBatteryWidgetV10Window', None)
    if not hwnd:
        raise RuntimeError('Widget is not running')
    before = win32gui.GetWindowRect(hwnd)
    if args.exercise_recovery:
        left, top, right, bottom = before
        win32gui.SetWindowPos(hwnd, 0, left - 40, top - 40, right-left, bottom-top,
                              win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
        win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowRect(hwnd) == before:
                break
            time.sleep(0.1)
        else:
            raise AssertionError('Widget failed to restore visibility and attachment')
    style = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
    assert style & win32con.WS_EX_TOPMOST
    assert style & win32con.WS_EX_NOACTIVATE
    assert style & win32con.WS_EX_TRANSPARENT
    print(json.dumps({'visible': bool(win32gui.IsWindowVisible(hwnd)),
                      'rect': win32gui.GetWindowRect(hwnd),
                      'recovery_tested': args.exercise_recovery}))


if __name__ == '__main__':
    main()
