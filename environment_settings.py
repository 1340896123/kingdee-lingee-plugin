"""为本机插件按需启动环境配置页，并复用相同数据库的管理进程。"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx

from environments import database_path

# 服务标识用于识别自己的配置页，避免误打开占用同一端口的其他服务。
SETTINGS_SERVICE = "lingee-environment-manager"
SETTINGS_VERSION = "1.2.0"
LOCAL_SETTINGS_ENV = "LINGEE_LOCAL_SETTINGS"
ROOT = Path(__file__).resolve().parent
# 优先使用原端口，旧版本仍占用时另起端口；18787 留给 Action 服务。
SETTINGS_PORTS = (18786, *range(18788, 18808))


def configuration_id() -> str:
    return hashlib.sha256(os.path.normcase(str(database_path())).encode()).hexdigest()[:24]


def local_settings_enabled() -> bool:
    return os.environ.get(LOCAL_SETTINGS_ENV) == "true"


def require_local_settings() -> None:
    if not local_settings_enabled():
        raise ValueError("环境配置仅在本机插件中提供，请使用本机 stdio 连接打开")


def _runtime_file() -> Path:
    return database_path().parent / f"environment-manager-{configuration_id()}.json"


def _healthy(client: httpx.Client, url: str) -> bool:
    try:
        parsed = httpx.URL(url)
        if parsed.scheme != "http" or parsed.host != "127.0.0.1" or parsed.path not in {"", "/"}:
            return False
        response = client.get(url.rstrip("/") + "/api/health")
        data = response.json()
        return (response.status_code == 200 and data.get("service") == SETTINGS_SERVICE
                and data.get("configuration_id") == configuration_id()
                and data.get("version") == SETTINGS_VERSION)
    except (httpx.RequestError, ValueError, AttributeError):
        return False


@contextmanager
def _startup_lock():
    # 不同聊天可能同时打开配置页，用操作系统文件锁保证只启动一个管理进程。
    file = _runtime_file().with_suffix(".lock")
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a+b") as handle:
        if not file.stat().st_size:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _available_port() -> int:
    for port in SETTINGS_PORTS:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise ValueError("环境配置页的本机端口均被占用，请关闭不再使用的灵基配置页服务后重试")


class _BackgroundProcess:
    """管理进程的最小句柄；独立启动后不再属于 MCP 的退出清理范围。"""
    def __init__(self, pid: int):
        self.pid = pid
        self.returncode = None

    def poll(self):
        return None

    def terminate(self):
        try:
            os.kill(self.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def _spawn_background(port: int):
    log_file = _runtime_file().parent / "environment-manager.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, str(ROOT / "run.py"), "manage", "--port", str(port),
               "--config-db", str(database_path()), "--log-file", str(log_file)]
    if sys.platform == "win32":
        # 官方 MCP SDK 为 Windows 服务分配了退出时清理整个 Job Object 的任务对象。
        # 通过系统进程管理服务启动管理页，使页面不随聊天进程退出；窗口保持隐藏。
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        service = startup = process_type = inputs = result = None
        try:
            service = win32com.client.GetObject(r"winmgmts:{impersonationLevel=impersonate}!\\.\root\cimv2")
            startup = service.Get("Win32_ProcessStartup").SpawnInstance_()
            startup.ShowWindow = 0
            process_type = service.Get("Win32_Process")
            inputs = process_type.Methods_("Create").InParameters.SpawnInstance_()
            inputs.Properties_("CommandLine").Value = subprocess.list2cmdline(command)
            inputs.Properties_("CurrentDirectory").Value = str(ROOT)
            inputs.Properties_("ProcessStartupInformation").Value = startup
            result = process_type.ExecMethod_("Create", inputs)
            code = int(result.Properties_("ReturnValue").Value)
            if code:
                reasons = {2: "当前账户没有启动权限", 3: "当前账户权限不足", 8: "系统创建进程失败",
                           9: "Python 或接入服务路径不存在", 21: "启动参数不正确"}
                raise ValueError(f"环境配置页启动失败（{code}：{reasons.get(code, '系统未提供详细原因')}）")
            return _BackgroundProcess(int(result.Properties_("ProcessId").Value))
        finally:
            # 在释放 COM apartment 前先释放当前线程创建的对象。
            result = inputs = process_type = startup = service = None
            pythoncom.CoUninitialize()
    with log_file.open("ab") as log:
        return subprocess.Popen(
            command,
            cwd=ROOT, env={**os.environ, "LINGEE_CONFIG_DB": str(database_path())},
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            start_new_session=True,
        )


def ensure_settings_server() -> dict:
    require_local_settings()
    state_file = _runtime_file()
    with _startup_lock(), httpx.Client(timeout=0.5, follow_redirects=False, trust_env=False) as client:
        if state_file.exists():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
                if _healthy(client, state.get("url", "")):
                    return {"url": state["url"], "started": False}
            except (OSError, ValueError, AttributeError):
                pass
        default_url = f"http://127.0.0.1:{SETTINGS_PORTS[0]}"
        if _healthy(client, default_url):
            return {"url": default_url, "started": False}
        port = _available_port()
        url = f"http://127.0.0.1:{port}"
        log_file = state_file.parent / "environment-manager.log"
        process = _spawn_background(port)
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if _healthy(client, url):
                state_file.write_text(json.dumps({"url": url, "pid": process.pid}, ensure_ascii=False), encoding="utf-8")
                return {"url": url, "started": True}
            if process.poll() is not None:
                raise ValueError(f"环境配置页启动失败，进程退出码为 {process.returncode}；具体原因见 {log_file}")
            time.sleep(0.15)
        process.terminate()
        raise ValueError(f"环境配置页在 12 秒内未能启动，已停止本次进程；具体原因见 {log_file}")
