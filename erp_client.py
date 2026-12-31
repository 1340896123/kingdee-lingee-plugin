"""使用金蝶普通或增强 Token 认证，处理令牌有效期及业务错误。"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import threading
import time
from datetime import datetime
from typing import Any
from urllib.parse import urljoin

import httpx

from environments import SECRET_FIELDS, checked_url

# 认证与目录地址来自金蝶公开实现，并在测试环境验证。
LOGIN_PATH = "/api/login.do"
APP_TOKEN_PATH = "/api/getAppToken.do"
# 增强认证沿用内置金蝶 kd_auth.py 的标准请求字段，不需要用户密码。
OAUTH_TOKEN_PATH = "/kapi/oauth2/getToken"
API_LIST_PATH = "/kapi/v2/open/openapi_apilist/queryByApp"
# 提前一分钟更新令牌；最多保留 32 个环境版本，缓存仅在内存中保存。
TOKEN_MARGIN_SECONDS = 60
MAX_TOKEN_CACHE = 32
REQUEST_TIMEOUT_SECONDS = 20.0
# 相对有效期最多缓存五分钟，兼容 ERP 版本返回秒或毫秒的差异。
MAX_RELATIVE_TOKEN_TTL = 300
# 固定屏蔽这些凭证字段，防止接口回包把令牌传给模型或写入报告。
PRIVATE_KEYS = {"accesstoken", "apptoken", "refreshtoken", "clientsecret", "appsecret",
                "gatewayidentity", "xacgwidentity", "authorization", "bearertoken", "mcptoken", "idtoken", "token"}
_token_cache: dict[str, tuple[str, float]] = {}
_token_lock = threading.RLock()


class ERPError(ValueError):
    """对用户可见的具体错误，不携带原始请求或凭证。"""


def redact(value: Any, profile: dict | None = None) -> Any:
    if isinstance(value, dict):
        return {key: "[已隐藏]" if re.sub(r"[^a-z0-9]", "", str(key).lower()) in PRIVATE_KEYS
                else redact(item, profile) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, profile) for item in value]
    if isinstance(value, str) and profile:
        for key in (*SECRET_FIELDS, "access_token", "app_token"):
            secret = profile.get(key)
            if secret:
                value = value.replace(secret, "[已隐藏]")
    return value


def resolve_url(base: str, path: str) -> str:
    base = checked_url(base).rstrip("/")
    candidate = path.strip()
    if not candidate or candidate.startswith("//") or "\\" in candidate:
        raise ValueError("请输入当前环境下的接口路径")
    base_url = httpx.URL(base)
    requested = httpx.URL(urljoin(base + "/", candidate.lstrip("/")))
    if (requested.scheme, requested.host, requested.port) != (base_url.scheme, base_url.host, base_url.port):
        raise ValueError("请求地址必须属于当前启用的环境")
    if requested.userinfo or requested.fragment:
        raise ValueError("接口地址不能包含账号、密码或片段")
    base_path = base_url.path.rstrip("/")
    # 解码后的路径也必须在环境根目录内，拒绝编码的目录跳转。
    path_parts = requested.path.split("/")
    if ".." in path_parts or "." in path_parts or (base_path and not (
        requested.path == base_path or requested.path.startswith(base_path + "/")
    )):
        raise ValueError("接口路径超出了当前环境的地址范围")
    return str(requested)


def business_error(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    code = data.get("errorCode", data.get("error_code"))
    failed = data.get("status") is False or data.get("success") is False or data.get("state") == "error"
    if code is not None and str(code) not in {"", "0", "200"}:
        failed = True
    if failed:
        message = (data.get("message") or data.get("errorMsg") or data.get("error_desc")
                   or data.get("error_description") or "服务没有提供错误说明")
        return f"错误码 {code}：{message}" if code is not None else str(message)
    return None


def _send(client: httpx.Client, profile: dict, method: str, path: str, **kwargs) -> httpx.Response:
    try:
        return client.request(method, resolve_url(profile["base_url"], path), **kwargs)
    except httpx.TimeoutException:
        raise ERPError(f"访问 {path.split('?')[0]} 超时，请检查 ERP 服务及网络") from None
    except httpx.RequestError as exc:
        raise ERPError(f"访问 ERP 失败（{type(exc).__name__}），请检查地址、端口及 HTTPS 证书") from None


def _json(response: httpx.Response, profile: dict, operation: str) -> Any:
    if response.status_code >= 300:
        raise ERPError(f"{operation}返回 HTTP {response.status_code}，请检查接口地址和访问权限")
    try:
        data = response.json()
    except ValueError:
        raise ERPError(f"{operation}没有返回 JSON，可能访问到了登录页或代理错误页") from None
    error = business_error(data)
    if error:
        raise ERPError(redact(f"{operation}失败，{error}", profile)[:600])
    return data


def _identity_headers(profile: dict) -> dict[str, str]:
    return {"x-acgw-identity": profile["gateway_identity"]} if profile.get("gateway_identity") else {}


def check_app_credentials(profile: dict) -> None:
    """仅检查应用凭证；没有用户账号时不能把此结果当成业务连接成功。"""
    with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False) as client:
        response = _send(client, profile, "POST", APP_TOKEN_PATH, json={
            # 金蝶认证的字段名必须与公开 API 保持一致。
            "appId": profile["client_id"], "appSecret": profile["client_secret"],
            "accountId": profile["data_center"], "tenantid": profile["data_center"],
        }, headers=_identity_headers(profile))
        data = _json(response, profile, "应用密钥验证")
        detail = data.get("data") if isinstance(data, dict) else None
        if not isinstance(detail, dict):
            raise ERPError("应用密钥验证失败：响应缺少 data 对象，请检查认证接口是否兼容")
        error = business_error(detail)
        if error or not detail.get("app_token"):
            raise ERPError(redact(f"应用密钥验证失败：{error or '响应缺少 app_token'}", profile))


def _cache_key(profile: dict) -> str:
    # 用户、地址或密钥变更后不能复用上一份用户令牌。
    fields = ("base_url", "data_center", "client_id", "client_secret", "gateway_identity", "erp_user",
              "erp_user_type", "auth_mode", "enhanced_username")
    return hashlib.sha256(json.dumps([profile.get(key, "") for key in fields]).encode()).hexdigest()


def _requires_enhanced(response: httpx.Response) -> bool:
    """只有普通接口明确要求增强 Token 时才切换，其他认证失败保留具体原因。"""
    try:
        data = response.json()
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    error = business_error(data)
    if not error:
        return False
    message = error.lower()
    return (str(data.get("errorCode", data.get("error_code", ""))) == "401"
            or response.status_code == 401) and (
        "/kapi/oauth2/gettoken" in message or ("增强" in message and "token" in message))


def _request_user_token(client: httpx.Client, profile: dict, mode: str) -> httpx.Response:
    if mode == "enhanced":
        return _send(client, profile, "POST", OAUTH_TOKEN_PATH, json={
            # 字段与金蝶增强认证接口一致；username 是 ERP 登录用户名。
            "username": profile.get("enhanced_username") or profile.get("erp_user", ""),
            "client_id": profile["client_id"], "client_secret": profile["client_secret"],
            "accountId": profile["data_center"], "language": "zh_CN",
            # 每次请求重新生成随机数和本机时间，不保存到环境配置。
            "nonce": f"{secrets.randbelow(10**12):012d}",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }, headers=_identity_headers(profile))
    return _send(client, profile, "POST", LOGIN_PATH, json={
        # 原有普通 AccessToken 认证保持原参数，账号类型仅用于此接口。
        "appId": profile["client_id"], "appSecret": profile["client_secret"],
        "accountId": profile["data_center"], "user": profile["erp_user"],
        "usertype": profile.get("erp_user_type", "Mobile"),
    }, headers=_identity_headers(profile))


def _token_expiry(detail: dict) -> float:
    now = time.time()
    try:
        if detail.get("expire_time") is not None:
            expiry = float(detail["expire_time"])
            if expiry > 100_000_000_000:
                expiry /= 1000
        elif detail.get("expires_in") is not None:
            duration = float(detail["expires_in"])
            if not math.isfinite(duration):
                raise ValueError("有效期必须是有限数字")
            # 本次 ERP 实测约 7200000 毫秒；超过一天的相对值按毫秒保守处理。
            if duration > 86400:
                duration /= 1000
            expiry = now + min(duration, MAX_RELATIVE_TOKEN_TTL)
        else:
            return now + MAX_RELATIVE_TOKEN_TTL
    except (ValueError, TypeError, OverflowError):
        raise ERPError("ERP 返回的令牌有效期不是有效数字，请检查认证服务") from None
    if not math.isfinite(expiry) or expiry <= now:
        raise ERPError("ERP 返回的访问令牌已过期或有效期无效，请检查服务器时间和认证服务")
    return expiry


def access_token(profile: dict, *, refresh: bool = False) -> str:
    mode = profile.get("auth_mode", "auto")
    if mode not in {"auto", "normal", "enhanced"}:
        raise ERPError("认证方式无效，请在环境配置中重新选择")
    if not profile.get("erp_user") and not (mode == "enhanced" and profile.get("enhanced_username")):
        raise ERPError("请填写 ERP 用户账号，并选择手机号、邮箱或用户名；业务接口需要用户访问令牌")
    key = _cache_key(profile)
    with _token_lock:
        cached = _token_cache.get(key)
        if not refresh and cached and cached[1] > time.time() + TOKEN_MARGIN_SECONDS:
            return cached[0]
        # 强制更新失败后不再保留旧令牌，避免后续请求继续使用已失效的值。
        _token_cache.pop(key, None)
        selected_mode = "normal" if mode == "auto" else mode
        with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False) as client:
            response = _request_user_token(client, profile, selected_mode)
            if mode == "auto" and _requires_enhanced(response):
                selected_mode = "enhanced"
                response = _request_user_token(client, profile, selected_mode)
            operation = "增强 Token 认证" if selected_mode == "enhanced" else "ERP 用户认证"
            data = _json(response, profile, operation)
        detail = data.get("data") if isinstance(data, dict) else None
        if not isinstance(detail, dict):
            raise ERPError(f"{operation}失败：响应缺少 data 对象，请检查认证接口是否兼容")
        error = business_error(detail)
        token = detail.get("access_token")
        if error or not isinstance(token, str) or not token:
            raise ERPError(redact(f"{operation}失败：{error or '响应缺少 access_token'}", profile))
        expiry = _token_expiry(detail)
        if len(_token_cache) >= MAX_TOKEN_CACHE:
            _token_cache.pop(next(iter(_token_cache)))
        _token_cache[key] = (token, expiry)
        return token


def api_headers(profile: dict, *, refresh: bool = False) -> dict[str, str]:
    token = access_token(profile, refresh=refresh)
    return {
        **_identity_headers(profile), "Accept": "application/json", "Accept-Language": "zh-CN",
        # AI 元数据接口使用 access_token，开放平台目录使用 accesstoken。
        "access_token": token, "accesstoken": token, "Authorization": f"Bearer {token}", "api": "true",
    }


def request_api(profile: dict, method: str, path: str, query: dict | None = None, body: Any = None) -> dict:
    headers = api_headers(profile)
    with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False) as client:
        response = _send(client, profile, method, path, headers=headers, params=query, json=body)
        try:
            data = response.json()
        except ValueError:
            data = None
        code = str(data.get("errorCode", data.get("error_code", ""))) if isinstance(data, dict) else ""
        # 只重试只读 GET；写操作不自动重发，避免重复创建或重复提交。
        if method == "GET" and (response.status_code == 401 or code == "401"):
            headers = api_headers(profile, refresh=True)
            response = _send(client, profile, method, path, headers=headers, params=query)
        data = _json(response, profile, "ERP 接口")
    return redact({"status_code": response.status_code, "url": str(response.url),
            "headers": {"content_type": response.headers.get("content-type", ""),
                        "request_id": response.headers.get("traceid", response.headers.get("x-request-id", ""))},
            "body": data}, {**profile, "access_token": headers["access_token"]})


def list_apis(profile: dict, appid_number: str, page_no: int = 1, page_size: int = 20) -> dict:
    if not appid_number.strip():
        raise ValueError("请填写业务应用编码 appid_number；它与第三方应用 ID 不是同一个字段")
    if page_no < 1 or not 1 <= page_size <= 100:
        raise ValueError("页码必须大于零，每页条数必须在 1 到 100 之间")
    return request_api(profile, "GET", API_LIST_PATH, {
        "appid_number": appid_number.strip(), "pageNo": str(page_no), "pageSize": str(page_size),
    })
