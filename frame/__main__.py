"""python -m frame: the room's native window (p7 §14.2). frame/run.cmd is the double-click."""
import ctypes

# Per-monitor-v2 DPI awareness BEFORE anything can create a window: every rect the frame saves is physical pixels,
# and a process that is not per-monitor aware gets scaled, wrong ones on the 144-DPI monitor.
ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))

import sys  # noqa: E402

from . import startup  # noqa: E402


def _load_main():
    from .host import main
    return main


# startup.launch records the launch BEFORE the host's imports run, and names whatever then fails (pythonw shows nothing).
sys.exit(startup.launch(sys.argv[1:], _load_main))
