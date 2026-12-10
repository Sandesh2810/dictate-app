"""Makes a double-click on Dictate.exe start Dictate.

Dictate.exe is python.org's own pythonw.exe under another name (so it keeps the Python
Software Foundation signature that Smart App Control checks). Started with no arguments,
Python would just exit; dictate_autorun.pth runs this file while Python starts up, and it
launches `Dictate.exe -m dictate` instead. Any other use of the bundled Python is untouched.
"""
import os
import sys


def _launch() -> None:
    exe = sys.executable or ""
    if os.path.basename(exe).lower() != "dictate.exe":
        return
    if len(getattr(sys, "orig_argv", [exe])) > 1:  # started with arguments: a normal run
        return
    import subprocess
    subprocess.Popen([exe, "-m", "dictate"], cwd=os.path.dirname(exe), close_fds=True)
    os._exit(0)  # we are still inside Python's start-up: leave without running anything else


_launch()
