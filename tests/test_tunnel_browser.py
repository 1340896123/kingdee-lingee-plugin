"""真实 stdio MCP 协议和 Chromium 集成测试；本地 HTTP 页面只用于自动化测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.fernet import Fernet
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

API_TOOLS = {"call_erp_tool", "call_interface", "get_connection_diagnosis",
             "list_environments", "list_erp_apis", "list_erp_tools", "list_interfaces"}
BROWSER_TOOLS = {"browser_open", "browser_snapshot", "browser_screenshot", "browser_click",
                 "browser_fill", "browser_press", "browser_select", "browser_scroll", "browser_close"}


class PageHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        html = ('<!doctype html><html lang="zh"><title>Test Frame</title>'
                '<button onclick="this.textContent=\'Frame clicked\'">Frame button</button></html>'
                if self.path == "/frame" else
                '''<!doctype html><html lang="zh"><head><title>真实浏览器测试页</title></head>
                <body><h1>业务界面测试</h1><label>物料名称<input id="part" /></label>
                <label>分类<select id="category"><option>成品</option><option>原材料</option></select></label>
                <button onclick="document.querySelector('#result').textContent=document.querySelector('#part').value+'-'+document.querySelector('#category').value;document.cookie='test_session=persisted; Max-Age=3600; path=/'">保存测试</button>
                <input type="password" autocomplete="current-password" id="password">
                <p id="result"></p><p id="session"></p><iframe src="/frame"></iframe>
                <script>document.querySelector('#session').textContent=document.cookie.includes('test_session=')?'Session persisted':'No session';</script>
                </body></html>''')
        data = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@asynccontextmanager
async def client(env: dict):
    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "tunnel_stdio.py")],
                                   env=env, cwd=str(ROOT))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            yield s


def isolated_env(directory: str) -> dict:
    env = {**os.environ, "LINGEE_CONFIG_DB": str(Path(directory) / "environments.sqlite3"),
           "LINGEE_LOCAL_SETTINGS": "true", "LINGEE_ALLOW_WRITE": "false",
           "LINGEE_BROWSER_ENABLED": "false", "LINGEE_BROWSER_ALLOW_INTERACTION": "false"}
    for key in ("LINGEE_BASE_URL", "LINGEE_BEARER_TOKEN", "LINGEE_CONFIG_KEY",
                "LINGEE_BROWSER_START_URL", "LINGEE_BROWSER_ALLOWED_ORIGINS", "LINGEE_BROWSER_HEADED"):
        env.pop(key, None)
    return env


class TunnelTest(unittest.IsolatedAsyncioTestCase):
    async def test_remote_tools_exclude_local_management(self):
        with tempfile.TemporaryDirectory() as directory:
            async with client(isolated_env(directory)) as s:
                self.assertEqual({t.name for t in (await s.list_tools()).tools}, API_TOOLS)
                diag = await s.call_tool("get_connection_diagnosis", {})
                self.assertFalse(diag.isError)
                self.assertFalse(diag.structuredContent["environment_settings_available"])
                self.assertFalse(diag.structuredContent["write_calls_enabled"])
                result = await s.call_tool("call_interface", {"method": "POST", "path": "/api"})
                self.assertTrue(result.isError)

    async def test_real_browser_via_stdio(self):
        if os.name == "nt":
            self.skipTest("本测试配置使用 Linux Fernet；Windows 请运行真实环境验证")
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            self.skipTest("可选 Playwright 未安装")
        executable = os.environ.get("LINGEE_BROWSER_EXECUTABLE")
        if executable and not Path(executable).is_file():
            self.fail("LINGEE_BROWSER_EXECUTABLE 不存在")
        if not executable:
            async with async_playwright() as p:
                if not Path(p.chromium.executable_path).is_file():
                    self.skipTest("未安装完整 Chromium；可设置真实浏览器可执行文件")
        from environments import save_profile
        from unittest.mock import patch

        server = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as directory:
                env = isolated_env(directory)
                env.update({"LINGEE_CONFIG_KEY": Fernet.generate_key().decode(),
                            "LINGEE_BROWSER_ENABLED": "true"})
                host = f"http://127.0.0.1:{server.server_port}"
                # 仅本地测试页面的独立配置，未调用/替代任何金蝶业务接口。
                with patch.dict(os.environ, {"LINGEE_CONFIG_DB": env["LINGEE_CONFIG_DB"],
                                             "LINGEE_CONFIG_KEY": env["LINGEE_CONFIG_KEY"]}):
                    save_profile({"name": "browser-test", "base_url": host, "environment_type": "lingee_bearer",
                                  "data_center": "", "client_id": "", "mcp_url": "", "erp_user": "",
                                  "client_secret": "", "gateway_identity": "", "bearer_token": "test-only",
                                  "mcp_token": "", "enabled": True})
                async with client(env) as s:
                    self.assertEqual({t.name for t in (await s.list_tools()).tools}, API_TOOLS | BROWSER_TOOLS)
                    opened = await s.call_tool("browser_open", {})
                    self.assertFalse(opened.isError, opened)
                    snap = await s.call_tool("browser_snapshot", {})
                    self.assertFalse(snap.isError, snap)
                    self.assertIn("物料名称", str(snap.structuredContent))
                    self.assertTrue((await s.call_tool("browser_click", {"role":"button","name":"保存测试"})).isError)
                    self.assertFalse((await s.call_tool("browser_close", {})).isError)

                env.update({"LINGEE_ALLOW_WRITE": "true", "LINGEE_BROWSER_ALLOW_INTERACTION": "true"})
                async with client(env) as s:
                    async def call(name, args=None):
                        result = await s.call_tool(name, args or {})
                        self.assertFalse(result.isError, result)
                        return result
                    await call("browser_open")
                    await call("browser_fill", {"css":"#part","value":"测试物料"})
                    await call("browser_press", {"css":"#part","key":"Home"})
                    await call("browser_select", {"css":"#category","label":"原材料"})
                    await call("browser_click", {"role":"button","name":"保存测试"})
                    snapshot = await call("browser_snapshot")
                    self.assertIn("测试物料-原材料", str(snapshot.structuredContent))
                    # iframe 使用实际快照的框架索引。
                    frames = snapshot.structuredContent["frames"]
                    idx = next(f["frame_index"] for f in frames if "Frame button" in f["snapshot"])
                    await call("browser_click", {"role":"button","name":"Frame button","frame_index":idx})
                    self.assertIn("Frame clicked", str((await call("browser_snapshot")).structuredContent))
                    shot = await call("browser_screenshot")
                    self.assertTrue(any(isinstance(c, ImageContent) and c.mimeType == "image/png"
                                        for c in shot.content))
                    self.assertTrue((await s.call_tool("browser_fill", {"css":"#password","value":"must-not-enter"})).isError)
                    self.assertTrue((await s.call_tool("browser_open", {"path":"http://127.0.0.1:1/"})).isError)
                    await call("browser_scroll", {"pixels":80})
                    await call("browser_close")
                    await call("browser_open")
                    self.assertIn("Session persisted", str((await call("browser_snapshot")).structuredContent))
                    await call("browser_close")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
