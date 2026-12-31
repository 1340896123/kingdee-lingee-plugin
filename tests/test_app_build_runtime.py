"""验证 app-build 的进程内配置适配、原始参数传递和只读控制。"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import environments

PLUGIN = Path(__file__).resolve().parents[1] / "plugins" / "kingdee-lingee"
RUNNER = PLUGIN / "scripts" / "app_build_runtime.py"
pytestmark = pytest.mark.skipif(
    not (PLUGIN / "vendor" / "kd-builtin-skills" / "app-build" / "scripts" / "kd_auth.py").is_file(),
    reason="app-build 适配检查需要先运行 scripts/import-app-build.ps1 导入原始技能",
)
spec = importlib.util.spec_from_file_location("tested_app_build_runtime", RUNNER)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


@pytest.fixture
def child_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("LINGEE_CONFIG_DB", str(tmp_path / "config.sqlite3"))
    values = dict(name="适配测试", base_url="https://erp.example.test/ierp", environment_type="ai_suite",
                  data_center="123", client_id="test-app", client_secret="unit-private-secret",
                  gateway_identity="unit-private-gateway", bearer_token="", mcp_url="", mcp_token="",
                  enabled=True, erp_user="unit-user", erp_user_type="UserName", mcp_transport="streamable-http")
    environments.save_profile(values)
    env = runtime.execution_environment(runtime.plugin_connection())
    env["LINGEE_BUILD_DIR"] = str(tmp_path / "native-client")
    return env, tmp_path


def child(code, setup):
    env, directory = setup
    result = subprocess.run([sys.executable, "-c", code], cwd=directory, env=env, capture_output=True,
                            text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    return result


def test_original_cli_accepts_forwarded_arguments(child_environment):
    env, directory = child_environment
    result = subprocess.run([sys.executable, str(RUNNER), "mcp", "--stdout", "list", "--help"],
                            cwd=directory, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    assert "--page-size" in result.stdout


def test_configuration_uses_plugin_store_without_plaintext_file(child_environment):
    result = child('''
import json,kd_env_loader
config=kd_env_loader.load_effective_skill_config()
assert config['server']['appSecret']=='unit-private-secret'
assert config['server']['userType']=='UserName'
print(json.dumps({'environment':config['server']['envName'],'value':config['server']['appSecret']}))
''', child_environment)
    data = json.loads(result.stdout)
    assert data == {"environment": "适配测试", "value": "[已隐藏]"}
    assert not (child_environment[1] / "native-client" / ".kd" / "config.json").exists()


def test_readonly_post_respects_environment_context_path(child_environment):
    result = child('''
import json,urllib.request,_http_client
calls=[]
class Response:
 def __enter__(self):return self
 def __exit__(self,*args):pass
 def read(self):return b'{"status":true,"data":{"items":[]}}'
def request(req,**kwargs):calls.append(req.full_url);return Response()
urllib.request.urlopen=request
value=_http_client.http_post_json('https://erp.example.test/ierp/kapi/v2/devportal/ai-meta/mcpserver/list',{})
assert value['status'] and len(calls)==1
print(json.dumps({'calls':len(calls)}))
''', child_environment)
    assert json.loads(result.stdout)["calls"] == 1


def test_write_is_rejected_before_network(child_environment):
    result = child('''
import json,urllib.request,_http_client
def request(*args,**kwargs):raise AssertionError('不应发送网络请求')
urllib.request.urlopen=request
try:_http_client.http_post_json('https://erp.example.test/ierp/kapi/v2/devportal/ai-meta/mcpserver/save',{})
except ValueError as exc:assert '只读' in str(exc)
else:raise AssertionError('应拒绝写入')
print(json.dumps({'blocked':True}))
''', child_environment)
    assert json.loads(result.stdout)["blocked"]


def test_current_environment_credentials_cannot_be_sent_to_other_host(child_environment):
    result = child('''
import json,urllib.request,_http_client
def request(*args,**kwargs):raise AssertionError('不应发送网络请求')
urllib.request.urlopen=request
try:_http_client.http_post_json('https://other.example.test/ierp/kapi/v2/devportal/ai-meta/mcpserver/list',{})
except ValueError as exc:assert '地址' in str(exc)
else:raise AssertionError('应拒绝其他服务器')
print(json.dumps({'blocked':True}))
''', child_environment)
    assert json.loads(result.stdout)["blocked"]


def test_script_path_stays_inside_bundled_app_build():
    with pytest.raises(ValueError, match="app-build"):
        runtime.checked_script("../../../../run.py")
    assert runtime.checked_script("skills/mcp-server/scripts/mcp_cli.py").name == "mcp_cli.py"


@pytest.mark.parametrize("mode,normal", [("normal", True), ("enhanced", False), ("auto", False)])
def test_auth_configuration_uses_saved_mode_and_username(child_environment, mode, normal):
    _, profile = environments.active_profile(include_credentials=True)
    profile.update(auth_mode=mode, enhanced_username="enhanced-login", bearer_token="", mcp_token="", enabled=None)
    environments.save_profile(profile, profile["id"])
    result = child('''
import json,kd_env_loader
config=kd_env_loader.load_effective_skill_config()['server']
raw=kd_env_loader.load_kd_config()['env']['适配测试']
assert config['normalAccessToken'] is ''' + str(normal) + '''
assert raw['normalAccessToken'] is ''' + str(normal) + '''
assert config['loginUser']==''' + repr("unit-user" if normal else "enhanced-login") + '''
print(json.dumps({'configuration_matches':True}))
''', child_environment)
    assert json.loads(result.stdout)["configuration_matches"]


def test_cloud_package_connection_resolves_plugin_root(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "PLUGIN_ROOT", tmp_path)
    config = {"mcpServers": {"lingee": {"command": "uv", "cwd": "${PLUGIN_ROOT}",
              "env": {"LINGEE_ALLOW_WRITE": "false", "SAMPLE_PATH": "${PLUGIN_ROOT}/example"}}}}
    (tmp_path / ".mcp.json").write_text(json.dumps(config), encoding="utf-8")
    connection = runtime.plugin_connection()
    assert connection["command"] == sys.executable
    assert connection["cwd"] == str(tmp_path)
    assert connection["env"]["SAMPLE_PATH"] == str(tmp_path) + "/example"
