"""Double-click to rehearse the meeting on this computer."""
from pathlib import Path
import runpy

try:
    runpy.run_path(str(Path(__file__).resolve().parent / "tools/meeting_demo.py"), run_name="__main__")
except Exception as error:
    import tkinter.messagebox
    tkinter.messagebox.showerror("本机演练启动失败",
        "如已启动，请访问 http://127.0.0.1:18765/ 。\n" + str(error))
