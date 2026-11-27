

from __future__ import annotations

import os
import sys

def is_tty() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except (ValueError, OSError):
        return False

def _image_basename(pid: int) -> str | None:

    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_uint(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                import os

                return os.path.basename(buf.value).lower()
            return None
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None

def owns_console() -> bool:

    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        if not k32.GetConsoleWindow():
            return False
        arr = (ctypes.c_uint * 64)()
        count = int(k32.GetConsoleProcessList(arr, 64))
        if count <= 0:
            return False
        me = int(k32.GetCurrentProcessId())
        my_name = _image_basename(me) or ""
        for i in range(count):
            pid = int(arr[i])
            if pid == me:
                continue
            name = _image_basename(pid)
            if name is not None and name == my_name:
                continue
            return False
        return True
    except Exception:
        return False

def is_human() -> bool:

    return is_tty() and owns_console()

def pause(prompt: str = "按回车键关闭……") -> None:

    if not is_tty():
        return
    try:
        input(prompt)
        return
    except (EOFError, KeyboardInterrupt, OSError):
        pass

    try:
        os.system("pause >nul")
    except OSError:
        pass
