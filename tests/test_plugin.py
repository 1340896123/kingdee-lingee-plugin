"""针对真实接入中容易出错的认证、配置迁移及调用限制进行回归检查。"""

import json
import re
import sqlite3
import time
from datetime import datetime
from contextlib import asynccontextmanager

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.types import CallToolResult, ListToolsResult, Tool, ToolAnnotations

import environments
import erp_client
import erp_mcp
from manage_server import app as management_app
from action_server import app as action_app


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("LINGEE_CONFIG_DB", str(tmp_path / "config.sqlite3"))
    monkeypatch.delenv("LINGEE_PLUGIN_TOKEN", raising=False)
    monkeypatch.delenv("LINGEE_ALLOW_WRITE", raising=False)
    erp_client._token_cache.clear()
    return dict(name="回归测试", base_url="https://erp.example.test/ierp", environment_type="ai_suite",
                data_center="123", client_id="test-app", client_secret="example-secret",
                gateway_identity="example-gateway", bearer_token="", mcp_url="", mcp_token="",
                enabled=True, erp_user="test-user", erp_user_type="UserName", mcp_transport="streamable-http")


def mock_http(monkeypatch, handler):
    original = httpx.Client
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(erp_client.httpx, "Client", lambda **kw: original(transport=transport, **kw))


def test_token_cache_and_user_change(profile, monkeypatch):
    requests = []
    def handler(request):
        requests.append(json.loads(request.content))
        assert request.headers["x-acgw-identity"] == "example-gateway"
        return httpx.Response(200, json={"status": True, "data": {
            "access_token": "token-" + requests[-1]["user"], "expire_time": (time.time() + 3600) * 1000,
        }})
    mock_http(monkeypatch, handler)
    assert erp_client.access_token(profile) == erp_client.access_token(profile)
    assert len(requests) == 1
    changed = {**profile, "erp_user": "another-user"}
    assert erp_client.access_token(changed) == "token-another-user"
    assert len(requests) == 2


def test_http_200_business_error_hides_secret(profile, monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(200, json={
        "status": False, "errorCode": "603", "message": "用户不存在，" + profile["client_secret"],
    }))
    with pytest.raises(erp_client.ERPError, match="603") as error:
        erp_client.access_token(profile)
    assert "用户不存在" in str(error.value)
    assert profile["client_secret"] not in str(error.value)


def test_expired_token_is_not_cached(profile, monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(200, json={"data": {
        "access_token": "expired", "expire_time": (time.time() - 100) * 1000,
    }}))
    with pytest.raises(erp_client.ERPError, match="已过期"):
        erp_client.access_token(profile)
    assert not erp_client._token_cache


def test_auth_refresh_only_retries_get(profile, monkeypatch):
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("login.do"):
            return httpx.Response(200, json={"data": {"access_token": "valid-token"}})
        api_calls = [item for item in calls if not item[1].endswith("login.do")]
        if len(api_calls) == 1:
            return httpx.Response(200, json={"status": False, "errorCode": "401", "message": "令牌过期"})
        return httpx.Response(200, json={"status": True, "data": {"totalCount": 2}})
    mock_http(monkeypatch, handler)
    assert erp_client.list_apis(profile, "open")["body"]["data"]["totalCount"] == 2
    assert sum(path.endswith("login.do") for _, path in calls) == 2
    calls.clear()
    with pytest.raises(erp_client.ERPError, match="401"):
        erp_client.request_api(profile, "POST", "/kapi/test", body={})
    assert len([item for item in calls if item[0] == "POST" and item[1].endswith("/test")]) == 1


@pytest.mark.parametrize("path", ["https://outside.test/ierp/api", "//outside.test/api", "../admin", "%2e%2e/admin", "/api/../../admin"])
def test_rejects_paths_outside_environment(profile, path):
    with pytest.raises(ValueError):
        erp_client.resolve_url(profile["base_url"], path)


def test_migration_retains_credentials_and_selection(profile, tmp_path):
    path = tmp_path / "config.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""CREATE TABLE environments(id INTEGER PRIMARY KEY, name TEXT, base_url TEXT,
        environment_type TEXT, data_center TEXT, client_id TEXT, mcp_url TEXT, secrets BLOB);
        CREATE TABLE selection(id INTEGER PRIMARY KEY, environment_id INTEGER);""")
        db.execute("INSERT INTO environments VALUES (1, ?, ?, ?, ?, ?, ?, ?)",
                   (profile["name"], profile["base_url"], "ai_suite", "123", "test-app", "",
                    environments._credentials({"client_secret": "old-secret", "gateway_identity": "old-gateway"})))
        db.execute("INSERT INTO selection VALUES(1,1)")
    current = environments.active_profile(include_credentials=True)[1]
    assert current["enabled"] and current["client_secret"] == "old-secret"
    assert current["erp_user"] == "" and current["erp_user_type"] == "Mobile"
    assert current["auth_mode"] == "auto" and current["enhanced_username"] == ""
    assert b"old-secret" not in path.read_bytes()


def test_profile_edit_preserves_secrets_but_not_for_new_address(profile):
    environments.save_profile(profile)
    edit = {**profile, "client_secret": "", "gateway_identity": ""}
    environments.save_profile(edit, 1)
    assert environments.active_profile(include_credentials=True)[1]["client_secret"] == "example-secret"
    changed = {**edit, "base_url": "https://different.test/ierp"}
    assert not environments.prepared_profile(changed, 1)["client_secret"]
    with pytest.raises(ValueError, match="请填写"):
        environments.save_profile(changed, 1)
    assert environments.active_profile()[1]["base_url"] == profile["base_url"]


def test_exclusive_selection_and_no_legacy_fallback(profile, monkeypatch):
    environments.save_profile(profile)
    environments.save_profile({**profile, "name": "第二个环境"})
    assert [p["enabled"] for p in environments.list_profiles()["profiles"]] == [False, True]
    environments.set_enabled(2, False)
    monkeypatch.setenv("LINGEE_BASE_URL", "https://old.test")
    assert environments.active_profile() == (True, None)
    from server import connection
    with pytest.raises(ValueError, match="启用一个环境"):
        connection()


def test_probe_merges_credentials_and_reports_catalog_error(profile, monkeypatch):
    environments.save_profile(profile)
    import manage_server
    monkeypatch.setattr(manage_server, "access_token", lambda p, **kw: "hidden")
    def fail(p, *args):
        assert p["client_secret"] == "example-secret"
        raise erp_client.ERPError("错误码 403：第三方应用没有目录权限")
    monkeypatch.setattr(manage_server, "list_apis", fail)
    with TestClient(management_app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        result = client.post("/api/probe", json={**profile, "client_secret": "", "gateway_identity": "", "environment_id": 1})
        assert result.status_code == 200 and not result.json()["ok"]
        assert result.json()["checks"][0]["ok"]
        assert "没有目录权限" in result.text
        assert profile["client_secret"] not in client.get("/api/profiles").text
        invalid = client.post("/api/profiles", json={**profile, "gateway_identity": "private\nheader"})
        assert invalid.status_code == 422 and "private" not in invalid.text
        assert client.post("/api/profiles", json=profile, headers={"origin": "https://external.test"}).status_code == 403


def test_partial_probe_is_not_success(profile, monkeypatch):
    import manage_server
    monkeypatch.setattr(manage_server, "check_app_credentials", lambda p: None)
    with TestClient(management_app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        result = client.post("/api/probe", json={**profile, "erp_user": ""}).json()
        assert not result["ok"] and result["checks"][0]["ok"]
        assert "用户账号" in result["checks"][1]["message"]


def test_action_authentication_and_write_limit(profile, monkeypatch):
    monkeypatch.setenv("LINGEE_PLUGIN_TOKEN", "plugin-test-token")
    with TestClient(action_app) as client:
        assert client.get("/diagnosis").status_code == 401
        headers = {"Authorization": "Bearer plugin-test-token"}
        assert client.get("/diagnosis", headers=headers).status_code == 200
        result = client.post("/call", headers=headers, json={"method": "POST", "path": "/kapi/test"})
        assert result.status_code == 422 and "只允许 GET" in result.text


def test_mcp_credentials_never_forwarded_to_another_host(profile, monkeypatch):
    monkeypatch.setattr(erp_mcp, "access_token", lambda p: pytest.fail("不应获取 ERP 令牌"))
    assert erp_mcp._headers({**profile, "mcp_url": "https://other.test/mcp"}) == {}
    assert erp_mcp._headers({**profile, "mcp_url": "https://other.test/mcp", "mcp_token": "separate-token"}) == {
        "Authorization": "Bearer separate-token"}


def test_mcp_tool_schema_and_read_only_policy(profile, monkeypatch):
    invoked = []
    class Session:
        async def list_tools(self, cursor=None):
            return ListToolsResult(tools=[Tool(name="query", inputSchema={"type": "object", "required": ["limit"],
                "properties": {"limit": {"type": "integer"}}},
                annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False)),
                Tool(name="delete", inputSchema={"type": "object"})])
        async def call_tool(self, name, arguments):
            invoked.append(name)
            return CallToolResult(content=[], structuredContent={"total": 1})
    @asynccontextmanager
    async def fake_session(p):
        yield Session()
    monkeypatch.setattr(erp_mcp, "session_for", fake_session)
    async def verify():
        with pytest.raises(ValueError, match="未明确声明为只读"):
            await erp_mcp.call_tool(profile, "delete", {}, allow_write=False)
        with pytest.raises(ValueError, match="不符合"):
            await erp_mcp.call_tool(profile, "query", {"limit": "wrong"}, allow_write=False)
        result = await erp_mcp.call_tool(profile, "query", {"limit": 1}, allow_write=False)
        assert result["structuredContent"]["total"] == 1
    anyio.run(verify)
    assert invoked == ["query"]


def test_redaction_keeps_business_content(profile):
    assert erp_client.redact({"data": {"access_token": "secret", "appSecret": "secret", "name": "正常数据"}}) == {
        "data": {"access_token": "[已隐藏]", "appSecret": "[已隐藏]", "name": "正常数据"}}


def test_mcp_http_200_auth_error_returns_reason_without_waiting():
    response = httpx.Response(200, json={"jsonrpc": "2.0", "id": 1,
                                        "error": {"code": -32001, "message": "Unauthorized MCP access"}})
    async def verify():
        with pytest.raises(ValueError, match="MCP 服务拒绝了当前凭证"):
            await erp_mcp.reject_auth_error(response)
    anyio.run(verify)


def test_select_environment_changes_only_selection(profile, monkeypatch):
    environments.save_profile(profile)
    environments.save_profile({**profile, "name": "第二个环境", "enabled": False})
    monkeypatch.setenv("LINGEE_LOCAL_SETTINGS", "true")
    from server import select_environment
    result = select_environment("第二个环境")
    assert result["active_environment"] == "第二个环境"
    assert [p["enabled"] for p in environments.list_profiles()["profiles"]] == [False, True]
    assert "example-secret" not in json.dumps(result)
    assert "erp_user" not in result
    assert environments.active_profile(include_credentials=True)[1]["client_secret"] == "example-secret"
    with pytest.raises(ValueError, match="没有找到环境"):
        select_environment("不存在的环境")
    assert environments.active_profile()[1]["name"] == "第二个环境"


def test_environment_controls_require_local_connection(profile, monkeypatch):
    import environment_settings
    from server import select_environment
    monkeypatch.delenv("LINGEE_LOCAL_SETTINGS", raising=False)
    with pytest.raises(ValueError, match="本机插件"):
        environment_settings.ensure_settings_server()
    with pytest.raises(ValueError, match="本机插件"):
        select_environment("任何环境")
    assert environments.list_profiles()["profiles"] == []


def test_manager_health_identifies_configuration_without_secrets(profile):
    import environment_settings
    environments.save_profile(profile)
    with TestClient(management_app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        response = client.get("/api/health")
        assert response.status_code == 200
        assert response.json() == {"service": "lingee-environment-manager", "version": "1.2.0",
                                   "configuration_id": environment_settings.configuration_id()}
        assert "sqlite3" not in response.text and "example-secret" not in response.text


def test_environment_page_reuses_same_configuration(profile, monkeypatch):
    import environment_settings as settings
    monkeypatch.setenv("LINGEE_LOCAL_SETTINGS", "true")
    state = settings._runtime_file()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"url": "http://127.0.0.1:18788", "pid": 1234}), encoding="utf-8")
    monkeypatch.setattr(settings, "_healthy", lambda client, url: url == "http://127.0.0.1:18788")
    monkeypatch.setattr(settings.subprocess, "Popen", lambda *a, **kw: pytest.fail("不应重复启动管理页"))
    assert settings.ensure_settings_server() == {"url": "http://127.0.0.1:18788", "started": False}


def test_environment_page_starts_with_shared_database(profile, monkeypatch):
    import environment_settings as settings
    monkeypatch.setenv("LINGEE_LOCAL_SETTINGS", "true")
    calls = []
    class Process:
        pid = 4567
        returncode = None
        def poll(self):
            return None
    def launch(port):
        calls.append(port)
        return Process()
    monkeypatch.setattr(settings, "_available_port", lambda: 18789)
    monkeypatch.setattr(settings, "_healthy", lambda client, url: bool(calls))
    monkeypatch.setattr(settings, "_spawn_background", launch)
    result = settings.ensure_settings_server()
    assert result == {"url": "http://127.0.0.1:18789", "started": True}
    assert calls == [18789]
    assert settings._runtime_file().exists()
    assert "example-secret" not in settings._runtime_file().read_text(encoding="utf-8")


def test_manager_start_failure_has_specific_reason(profile, monkeypatch):
    import environment_settings as settings
    monkeypatch.setenv("LINGEE_LOCAL_SETTINGS", "true")
    class FailedProcess:
        pid = 4568
        returncode = 7
        def poll(self):
            return self.returncode
    monkeypatch.setattr(settings, "_available_port", lambda: 18789)
    monkeypatch.setattr(settings, "_healthy", lambda client, url: False)
    monkeypatch.setattr(settings, "_spawn_background", lambda *a, **kw: FailedProcess())
    with pytest.raises(ValueError, match="退出码为 7"):
        settings.ensure_settings_server()


def test_manager_rejects_other_services_or_database(profile):
    import environment_settings as settings
    def handler(request):
        return httpx.Response(200, json={"service": settings.SETTINGS_SERVICE, "version": settings.SETTINGS_VERSION,
                                         "configuration_id": "another-database"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert not settings._healthy(client, "http://127.0.0.1:18786")
        assert not settings._healthy(client, "https://outside.test")


def test_enhanced_token_payload_cache_and_headers(profile, monkeypatch):
    profile.update(auth_mode="enhanced", enhanced_username="erp-login")
    calls = []
    def handler(request):
        payload = json.loads(request.content)
        calls.append(payload)
        assert request.url.path == "/ierp/kapi/oauth2/getToken"
        assert request.headers["x-acgw-identity"] == profile["gateway_identity"]
        assert set(payload) == {"username", "client_id", "client_secret", "accountId", "language", "nonce", "timestamp"}
        assert payload["username"] == "erp-login"
        assert payload["client_id"] == profile["client_id"]
        assert payload["client_secret"] == profile["client_secret"]
        assert payload["accountId"] == profile["data_center"] and payload["language"] == "zh_CN"
        assert re.fullmatch(r"\d{12}", payload["nonce"])
        assert abs((datetime.now() - datetime.strptime(payload["timestamp"], "%Y-%m-%d %H:%M:%S")).total_seconds()) < 5
        return httpx.Response(200, json={"status": True, "errorCode": "0", "data": {
            "access_token": "enhanced-token", "refresh_token": "private-refresh", "expires_in": 7199991}})
    mock_http(monkeypatch, handler)
    assert erp_client.access_token(profile) == "enhanced-token"
    headers = erp_client.api_headers(profile)
    assert headers["access_token"] == headers["accesstoken"] == "enhanced-token"
    assert headers["Authorization"] == "Bearer enhanced-token" and headers["api"] == "true"
    assert len(calls) == 1
    erp_client.access_token(profile, refresh=True)
    assert len(calls) == 2 and calls[0]["nonce"] != calls[1]["nonce"]
    assert 0 < erp_client._token_cache[erp_client._cache_key(profile)][1] - time.time() <= 300


@pytest.mark.parametrize("status", [200, 401])
def test_auto_uses_enhanced_only_when_requested(profile, monkeypatch, status):
    profile.update(auth_mode="auto", enhanced_username="erp-login")
    paths = []
    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("login.do"):
            return httpx.Response(status, json={"status": False, "errorCode": "401",
                "message": "第三方应用已启用了增强Token认证，请使用/kapi/oauth2/getToken接口获取Token。"})
        assert json.loads(request.content)["username"] == "erp-login"
        return httpx.Response(200, json={"data": {"access_token": "enhanced-token", "expires_in": 7200}})
    mock_http(monkeypatch, handler)
    assert erp_client.access_token(profile) == "enhanced-token"
    assert paths == ["/ierp/api/login.do", "/ierp/kapi/oauth2/getToken"]


@pytest.mark.parametrize("mode,code,message", [
    ("auto", "603", "用户无效或不可用"),
    ("auto", "401", "应用密钥错误"),
    ("auto", "403", "第三方应用未授权"),
    ("normal", "401", "请使用/kapi/oauth2/getToken接口获取Token"),
])
def test_auth_errors_do_not_trigger_unrelated_fallback(profile, monkeypatch, mode, code, message):
    profile["auth_mode"] = mode
    paths = []
    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"status": False, "errorCode": code, "message": message})
    mock_http(monkeypatch, handler)
    with pytest.raises(erp_client.ERPError, match=code):
        erp_client.access_token(profile)
    assert paths == ["/ierp/api/login.do"] and not erp_client._token_cache


def test_auth_mode_and_enhanced_username_have_separate_cache(profile, monkeypatch):
    paths = []
    def handler(request):
        paths.append(request.url.path)
        body = json.loads(request.content)
        return httpx.Response(200, json={"data": {"access_token": body.get("username", "normal-token")}})
    mock_http(monkeypatch, handler)
    assert erp_client.access_token(profile) == "normal-token"
    profile.update(auth_mode="enhanced", enhanced_username="first-user")
    assert erp_client.access_token(profile) == "first-user"
    profile["enhanced_username"] = "second-user"
    assert erp_client.access_token(profile) == "second-user"
    assert len(paths) == 3


@pytest.mark.parametrize("duration", [0, -1, "invalid", float("inf"), float("nan")])
def test_invalid_enhanced_expiry_is_not_cached(profile, monkeypatch, duration):
    profile["auth_mode"] = "enhanced"
    mock_http(monkeypatch, lambda request: httpx.Response(200, json={
        "data": {"access_token": "token", "expires_in": str(duration)}}))
    with pytest.raises(erp_client.ERPError, match="有效期|已过期"):
        erp_client.access_token(profile)
    assert not erp_client._token_cache


def test_enhanced_refresh_only_retries_get(profile, monkeypatch):
    profile["auth_mode"] = "enhanced"
    calls = []
    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("getToken"):
            return httpx.Response(200, json={"data": {"access_token": "fresh-token"}})
        api_calls = [path for method, path in calls if not path.endswith("getToken")]
        if len(api_calls) == 1:
            return httpx.Response(401, json={"status": False, "errorCode": "401", "message": "令牌过期"})
        return httpx.Response(200, json={"data": {"totalCount": 2}})
    mock_http(monkeypatch, handler)
    assert erp_client.list_apis(profile, "open")["body"]["data"]["totalCount"] == 2
    assert sum(path.endswith("getToken") for _, path in calls) == 2
    calls.clear()
    with pytest.raises(erp_client.ERPError, match="401"):
        erp_client.request_api(profile, "POST", "/kapi/test", body={})
    assert len(calls) == 1


def test_legacy_page_preserves_new_auth_settings(profile, monkeypatch):
    environments.save_profile({**profile, "auth_mode": "enhanced", "enhanced_username": "erp-login"})
    import manage_server
    def token(p, **kwargs):
        assert p["auth_mode"] == "enhanced" and p["enhanced_username"] == "erp-login"
        assert p["client_secret"] == profile["client_secret"]
        return "hidden"
    monkeypatch.setattr(manage_server, "access_token", token)
    monkeypatch.setattr(manage_server, "list_apis", lambda *args: {"body": {"data": {"totalCount": 2}}})
    with TestClient(management_app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        old_form = {**profile, "client_secret": "", "gateway_identity": "", "enabled": None}
        assert client.post("/api/probe", json={**old_form, "environment_id": 1}).json()["ok"]
        saved = client.put("/api/profiles/1", json=old_form)
        assert saved.status_code == 200
        current = saved.json()["profiles"][0]
        assert current["auth_mode"] == "enhanced" and current["enhanced_username"] == "erp-login"
        assert profile["client_secret"] not in saved.text
        invalid = client.put("/api/profiles/1", json={**old_form, "auth_mode": "other"})
        assert invalid.status_code == 422 and "认证方式" in invalid.text


def test_enhanced_username_alone_can_probe(profile, monkeypatch):
    import manage_server
    monkeypatch.setattr(manage_server, "access_token", lambda *args, **kw: "hidden")
    monkeypatch.setattr(manage_server, "list_apis", lambda *args: {"body": {"data": {"totalCount": 2}}})
    with TestClient(management_app, base_url="http://127.0.0.1", client=("127.0.0.1", 1234)) as client:
        result = client.post("/api/probe", json={**profile, "erp_user": "", "auth_mode": "enhanced", "enhanced_username": "erp-login"})
        assert result.status_code == 200 and result.json()["ok"]


def test_forced_auth_failure_drops_previous_cache(profile, monkeypatch):
    erp_client._token_cache[erp_client._cache_key(profile)] = ("old-token", time.time() + 3600)
    mock_http(monkeypatch, lambda request: httpx.Response(401))
    with pytest.raises(erp_client.ERPError):
        erp_client.access_token(profile, refresh=True)
    assert not erp_client._token_cache
