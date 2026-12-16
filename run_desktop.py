"""Windows exe 启动入口：起服务 + 开浏览器 + 写运行日志。"""
import os
import sys
import time
import threading
import webbrowser
import traceback
from pathlib import Path

import uvicorn

from app.main import app


def _log_path() -> Path:
    base = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent)
    return base / "run.log"


if getattr(sys, "frozen", False):
    # 控制台隐藏后，把输出写入 exe 旁的 run.log，便于排错
    sys.stdout = sys.stderr = open(_log_path(), "a", encoding="utf-8", buffering=1)


def _open_browser():
    time.sleep(1.5)
    webbrowser.open("http://127.0.0.1:8765")


if __name__ == "__main__":
    print("人情帐启动中：http://127.0.0.1:8765")
    threading.Thread(target=_open_browser, daemon=True).start()
    try:
        uvicorn.run(app, host="0.0.0.0", port=8765, log_level="warning")
    except Exception:
        traceback.print_exc()
        try:
            sys.stdout.flush()
        except Exception:
            pass
        raise
