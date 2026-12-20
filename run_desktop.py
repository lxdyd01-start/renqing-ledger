"""Windows exe 启动入口：起服务 + 开浏览器 + 写运行日志。"""
import json
import os
import sys
import time
import threading
import webbrowser
import traceback
import urllib.request
from pathlib import Path

BASE_URL = "http://127.0.0.1:8765"


def _log_path() -> Path:
    base = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parent)
    return base / "run.log"


if getattr(sys, "frozen", False):
    # 控制台隐藏后，把输出写入 exe 旁的 run.log，便于排错
    sys.stdout = sys.stderr = open(_log_path(), "a", encoding="utf-8", buffering=1)


def _open_browser(delay: float = 0):
    def _do():
        if delay:
            time.sleep(delay)
        webbrowser.open(BASE_URL)
    threading.Thread(target=_do, daemon=True).start()


def _already_running() -> bool:
    """已有本程序在跑时返回 True；探测失败一律按未运行处理。"""
    try:
        with urllib.request.urlopen(BASE_URL + "/api/health", timeout=1.5) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8"))
            return data.get("app") == "gift_ledger" and data.get("ok") is True
    except Exception:
        return False


def _show_error(msg: str):
    """隐藏控制台环境下，用系统弹窗提示启动失败原因。"""
    print(msg)
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, msg, "家庭随礼帐簿启动失败", 0x10)
    except Exception:
        pass


if __name__ == "__main__":
    if _already_running():
        print("家庭随礼帐簿已在运行，正在打开浏览器…")
        _open_browser()
        sys.exit(0)

    # 只在确实需要启动服务时才导入，避免重复启动时碰数据库
    from app.main import app
    import uvicorn

    print(f"家庭随礼帐簿启动中：{BASE_URL}")
    _open_browser(delay=1.5)
    try:
        uvicorn.run(app, host="0.0.0.0", port=8765, log_level="warning")
    except OSError as exc:
        _show_error(f"无法启动服务（端口 8765 可能被占用）：{exc}")
    except Exception:
        traceback.print_exc()
        try:
            sys.stdout.flush()
        except Exception:
            pass
        raise
