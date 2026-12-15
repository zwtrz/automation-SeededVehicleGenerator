"""Avoid passing the frozen Python DLL directory to Steam or BeamNG."""
import ctypes
import subprocess
import sys
import threading

_lock = threading.Lock()


def launch_child(*args, **kwargs):
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return subprocess.Popen(*args, **kwargs)
    with _lock:
        change = ctypes.windll.kernel32.SetDllDirectoryW
        if not change(None):
            raise ctypes.WinError()
        try:
            return subprocess.Popen(*args, **kwargs)
        finally:
            change(sys._MEIPASS)
