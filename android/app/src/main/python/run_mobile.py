"""Android App 的 Python 入口（由 Kotlin 前台服务调用）。

职责：
1. 把数据目录指向 App 私有目录（通过 RQ_DATA_DIR 环境变量），PC 逻辑不受影响；
2. 在回环地址启动人情帐 FastAPI 服务；
3. 提供 stop() 供退出时关闭服务。
"""
import os
import sys
import traceback

_server = None


def _prepare_env():
    """让 db.py 把数据写到 App 私有目录 files/rq_data。"""
    home = os.environ.get("HOME") or "."
    data_dir = os.path.join(home, "rq_data")
    os.makedirs(data_dir, exist_ok=True)
    os.environ["RQ_DATA_DIR"] = data_dir
    os.environ["RQ_MOBILE"] = "1"
    # Chaquopy 下把运行日志写到私有目录，便于排错
    try:
        log = os.path.join(data_dir, "run.log")
        sys.stdout = sys.stderr = open(log, "a", encoding="utf-8", buffering=1)
    except Exception:
        pass
    return data_dir


def main():
    global _server
    data = _prepare_env()
    print(f"人情帐 Android 启动中，数据目录：{data}")
    # 放在 import 之后无需重复检测：Kotlin 侧保证单实例服务
    from app.main import app
    import uvicorn

    config = uvicorn.Config(app, host="127.0.0.1", port=8765,
                            log_level="warning", loop="asyncio")
    _server = uvicorn.Server(config)
    try:
        _server.run()
    except Exception:
        traceback.print_exc()
        try:
            sys.stdout.flush()
        except Exception:
            pass


def stop():
    """退出 App 时由 Kotlin 调用，停止 uvicorn。"""
    global _server
    if _server is not None:
        _server.should_exit = True
