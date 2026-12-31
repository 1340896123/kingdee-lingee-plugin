"""在内存中适配 app-build 配置与认证，不修改上游脚本或生成明文密钥文件。"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

# 只读 POST 的地址来自原始技能与已经验证的接口；其他 POST 沿用插件的写入设置。
READONLY_POST_PATHS = frozenset({
    "/kapi/v2/devportal/ai-meta/mcpserver/list",
    "/kapi/v2/open/openapi_apilist/getApiInfoToSkill",
    "/kapi/v2/plmsm/modeltree/read_model_tree",
    "/kapi/v2/plmsm/model/read_model_metadata",
})
_profile = None
_private_values: set[str] = set()


class RedactedOutput:
    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        for value in sorted(_private_values, key=len, reverse=True):
            if value:
                text = text.replace(value, "[已隐藏]")
        return self.stream.write(text)

    def __getattr__(self, key):
        return getattr(self.stream, key)


def _current_profile() -> dict:
    global _profile
    if _profile is None:
        from environments import AI_SUITE, active_profile
        _, profile = active_profile(include_credentials=True)
        if not profile:
            raise ValueError("请先在插件的环境配置中启用一个 ERP 环境")
        if profile["environment_type"] != AI_SUITE:
            raise ValueError("app-build 需要 AI 套件环境，请在插件环境配置中切换")
        _profile = profile
        _private_values.update(str(profile[key]) for key in ("client_secret", "gateway_identity", "erp_user", "enhanced_username", "mcp_token")
                               if profile.get(key))
    return _profile


def effective_config(repo_root=None) -> dict:
    del repo_root
    profile = _current_profile()
    # 与原 kd_env_loader 的 server 字段保持一致，凭证仅存在当前 Python 进程中。
    server = {
        "baseUrl": profile["base_url"], "envName": profile["name"], "tenantId": "ierp",
        "appId": profile["client_id"], "appSecret": profile["client_secret"],
        "accountId": profile["data_center"], "user": profile.get("erp_user", ""),
        "loginUser": (profile.get("enhanced_username") or profile.get("erp_user", ""))
        if profile.get("auth_mode", "auto") != "normal" else profile.get("erp_user", ""),
        "userType": profile.get("erp_user_type", "Mobile"),
        # 普通或增强认证由同一份环境配置决定，实际令牌仍交给 erp_client 获取。
        "acgwIdentity": profile["gateway_identity"], "normalAccessToken": profile.get("auth_mode", "auto") == "normal",
        "appNumber": "", "bizCloudName": "", "isv": "", "authMode": "", "credentialRef": "", "compile": False,
    }
    return {"server": server, "pdm": {**server, "outputDir": "datamodel"},
            "preview": {"baseUrl": server["baseUrl"]}, "featureServer": {"baseUrl": server["baseUrl"]}}


def raw_config() -> dict:
    profile = _current_profile()
    raw = {"default": True, "url": profile["base_url"], "client_id": profile["client_id"],
           "client_secret": profile["client_secret"], "x-acgw-identity": profile["gateway_identity"],
           "accountId": profile["data_center"], "user": profile.get("erp_user", ""),
           "usertype": profile.get("erp_user_type", "Mobile"),
           "normalAccessToken": profile.get("auth_mode", "auto") == "normal", "language": "zh_CN"}
    return {"env": {profile["name"]: raw}}


def default_environment() -> dict:
    profile = _current_profile()
    return {**effective_config()["server"], "_raw": raw_config()["env"][profile["name"]]}


def configuration_is_managed(*args, **kwargs):
    raise ValueError("环境连接由插件的环境配置管理，请在配置页修改")


def get_token(config, base_url=None, *, force=False) -> str:
    from erp_client import access_token
    profile = _current_profile()
    base = (base_url or config.get("baseUrl") or profile["base_url"]).rstrip("/")
    if base != profile["base_url"].rstrip("/"):
        raise ValueError("本次命令的地址与插件当前环境不一致，请重新选择环境后运行")
    token = access_token(profile, refresh=force)
    _private_values.add(token)
    return token


def install() -> None:
    source = Path(os.environ["LINGEE_APP_BUILD_SOURCE"]).resolve()
    adapter = Path(os.environ["LINGEE_APP_BUILD_ADAPTER"]).resolve()
    if not (source / "scripts" / "kd_env_loader.py").is_file() or not (adapter / "environments.py").is_file():
        raise ValueError("找不到内置技能或接入服务")
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(source / "scripts"), str(adapter)]
    import kd_env_loader
    kd_env_loader.load_effective_skill_config = effective_config
    kd_env_loader.load_default_kd_env = default_environment
    kd_env_loader.load_kd_config = raw_config
    kd_env_loader.get_locale = lambda: "zh_CN"
    kd_env_loader.get_ai_output_language = lambda: "zh-CN"
    kd_env_loader.update_default_kd_env = configuration_is_managed
    kd_env_loader.update_pdm_kd_config = configuration_is_managed
    import kd_auth
    kd_auth.get_token = get_token
    import _http_client
    original_post = _http_client.http_post_json
    def post(url, data, *, headers=None, timeout=60, **kwargs):
        base = urlsplit(_current_profile()["base_url"])
        target = urlsplit(url)
        if (base.scheme, base.netloc) != (target.scheme, target.netloc):
            raise ValueError("请求地址与插件当前环境不一致")
        context = base.path.rstrip("/")
        if context and not target.path.startswith(context + "/"):
            raise ValueError("请求地址超出了插件当前环境的路径范围")
        endpoint = target.path[len(context):] if context else target.path
        if (os.environ.get("LINGEE_ALLOW_WRITE", "false").lower() not in {"true", "1", "yes"}
                and endpoint not in READONLY_POST_PATHS):
            raise ValueError("当前插件保持只读，本次命令需要写入 ERP；请先调整插件的 LINGEE_ALLOW_WRITE 设置")
        return original_post(url, data, headers=headers, timeout=timeout, **kwargs)
    _http_client.http_post_json = post
    sys.stdout = RedactedOutput(sys.stdout)
    sys.stderr = RedactedOutput(sys.stderr)
