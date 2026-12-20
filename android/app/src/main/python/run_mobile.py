"""Android App 的 Python 入口（由 Kotlin 前台服务调用）。

职责：
1. 用 Kotlin 传入的 App 私有目录作数据根目录（不依赖 HOME，避免环境差异）；
2. 显式定位 Chaquopy 提取出的 static 数据目录，避免 StaticFiles 初始化失败；
3. 把每个启动阶段和异常写入 boot_status.txt，供界面显示真实错误，而非空白页；
4. 在回环地址启动家庭随礼帐簿 FastAPI 服务，并提供 stop() 供退出。
"""
import os
import sys
import traceback

_server = None
_STATUS_FILE = None


def _status(msg: str):
    """把启动进度/错误写到状态文件，供 Kotlin 界面读取显示。"""
    global _STATUS_FILE
    try:
        if _STATUS_FILE is None:
            _STATUS_FILE = os.path.join(_DATA_DIR, "boot_status.txt")
        with open(_STATUS_FILE, "w", encoding="utf-8") as f:
            f.write(msg)
    except Exception:
        pass
    try:
        print(msg)
    except Exception:
        pass


_DATA_DIR = "."


def _prepare_env(files_dir: str | None) -> str:
    """确定数据目录并设置环境变量，PC 逻辑不受影响。"""
    global _DATA_DIR
    home = files_dir or os.environ.get("HOME") or "."
    _DATA_DIR = os.path.join(home, "rq_data")
    os.makedirs(_DATA_DIR, exist_ok=True)
    os.environ["RQ_DATA_DIR"] = _DATA_DIR
    os.environ["RQ_MOBILE"] = "1"
    # Chaquopy 默认把 stdout/stderr 打到 logcat；重定向到私有目录便于排错
    try:
        log = os.path.join(_DATA_DIR, "run.log")
        sys.stdout = sys.stderr = open(log, "a", encoding="utf-8", buffering=1)
    except Exception:
        pass
    return _DATA_DIR


def _prepare_static() -> str | None:
    """定位 Chaquopy 提取到文件系统的 static 目录，显式告知 app.main。

    Chaquopy 会在 app 包被 import 时把包内数据文件（static/*）解压到文件系统，
    可用相对 app.__file__ 的路径访问。这里主动解析并设置 RQ_STATIC_DIR，
    避免 app.main 在模块加载期用 __file__ 探测时找不到目录而中断启动。
    """
    try:
        import app  # 触发包数据文件提取
        app_dir = os.path.dirname(os.path.abspath(app.__file__))
        src = os.path.join(app_dir, "static")
        if os.path.isdir(src):
            os.environ["RQ_STATIC_DIR"] = src
            return src
    except Exception:
        pass
    # 兜底：相对本文件的位置（部分 Chaquopy 版本源码以原路径提供）
    try:
        alt = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "static")
        if os.path.isdir(alt):
            os.environ["RQ_STATIC_DIR"] = alt
            return alt
    except Exception:
        pass
    return None  # 交由 app.main 的默认探测逻辑处理


def main(files_dir: str | None = None):
    global _server
    try:
        data = _prepare_env(files_dir)
        _status("1/4 数据目录就绪")
        static = _prepare_static()
        _status("2/4 页面资源：" + (static if static else "默认探测"))
        _status("3/4 载入账本服务…")
        from app.main import app
        import uvicorn

        config = uvicorn.Config(app, host="127.0.0.1", port=8765,
                                log_level="warning", loop="asyncio")
        _server = uvicorn.Server(config)
        _status("4/4 服务启动中…")
        _server.run()
        _status("服务已退出")
    except BaseException:
        _status("启动失败：\n" + traceback.format_exc())
        try:
            sys.stdout.flush()
        except Exception:
            pass


def stop():
    """退出 App 时由 Kotlin 调用，停止 uvicorn。"""
    global _server
    if _server is not None:
        _server.should_exit = True
