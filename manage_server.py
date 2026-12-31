"""本机 ERP 环境管理页。与公开的 GPT Action 服务分开运行。"""

from pathlib import Path
from typing import Annotated, Literal

import anyio
import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from environments import AI_SUITE, checked_url, delete_profile, list_profiles, prepared_profile, save_profile, set_enabled
from erp_client import ERPError, access_token, check_app_credentials, list_apis, redact
from erp_mcp import list_tools
from environment_settings import SETTINGS_SERVICE, SETTINGS_VERSION, configuration_id


WEB_DIR = Path(__file__).with_name("web")
app = FastAPI(title="ERP 环境管理", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/assets", StaticFiles(directory=WEB_DIR))

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)]
Address = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2048)]
SecretText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=8192)]


class ProfileInput(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    base_url: Address
    environment_type: Literal["ai_suite", "lingee_bearer"]
    data_center: ShortText = ""
    client_id: ShortText = ""
    # 用户账号参与 ERP 认证，不需要用户密码。
    erp_user: ShortText = ""
    erp_user_type: Literal["Mobile", "Email", "UserName"] = "Mobile"
    # 认证方式与增强用户名独立保存，普通认证仍可使用手机号或邮箱。
    auth_mode: Literal["auto", "normal", "enhanced"] = "auto"
    enhanced_username: ShortText = ""
    client_secret: SecretText = ""
    gateway_identity: SecretText = ""
    bearer_token: SecretText = ""
    mcp_url: Address = ""
    mcp_token: SecretText = ""
    # 标准 HTTP 为默认值；旧版 ERP MCP 可以选择 SSE。
    mcp_transport: Literal["streamable-http", "sse"] = "streamable-http"
    # 编辑时保留空值可以避免旧页面意外切换当前环境。
    enabled: bool | None = None

    @field_validator("base_url", "mcp_url")
    @classmethod
    def validate_address(cls, value, info):
        if value or info.field_name == "base_url":
            return checked_url(value)
        return value

    @field_validator("bearer_token", "mcp_token", "gateway_identity")
    @classmethod
    def validate_bearer(cls, value):
        if any(ord(char) < 33 or ord(char) > 126 for char in value):
            raise ValueError("令牌和网关标识必须由可见的英文字符组成，不能包含换行")
        return value


class ToggleInput(BaseModel):
    enabled: bool


class ProbeInput(ProfileInput):
    # 编辑表单时读取该记录的已保存密钥，不修改数据库。
    environment_id: int | None = None


def profile_values(form: ProfileInput) -> dict:
    values = form.model_dump()
    # 旧页面没有这两个字段；编辑和测试时保留已保存的认证配置。
    for field in ("auth_mode", "enhanced_username"):
        if field not in form.model_fields_set:
            values.pop(field, None)
    return values


@app.middleware("http")
async def local_browser_only(request: Request, call_next):
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        return JSONResponse({"detail": "请在运行管理页的电脑上打开"}, status_code=403)
    if request.method in {"POST", "PUT", "DELETE"}:
        origin = request.headers.get("origin")
        if origin and origin != str(request.base_url).rstrip("/"):
            return JSONResponse({"detail": "请在环境管理页执行此操作"}, status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    )
    return response


@app.exception_handler(RequestValidationError)
async def invalid_form(request, exc):
    # 校验错误只返回提示，避免把请求里的密钥回显到页面。
    error = exc.errors()[0]
    label = {
        "name": "环境名",
        "base_url": "环境地址",
        "mcp_url": "MCP 地址",
        "environment_type": "环境类型",
        "auth_mode": "认证方式",
        "enhanced_username": "增强认证用户名",
    }.get(error["loc"][-1], "表单字段")
    detail = f"请检查{label}的内容和格式"
    return JSONResponse({"detail": detail}, status_code=422)


@app.exception_handler(LookupError)
async def missing_profile(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=404)


@app.exception_handler(ValueError)
async def invalid_profile(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.get("/")
def page():
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/health")
def health():
    return {"service": SETTINGS_SERVICE, "version": SETTINGS_VERSION,
            "configuration_id": configuration_id()}


@app.get("/api/profiles")
def profiles():
    return list_profiles()


@app.post("/api/profiles", status_code=201)
def create_profile(form: ProfileInput):
    save_profile(profile_values(form))
    return list_profiles()


@app.put("/api/profiles/{environment_id}")
def update_profile(environment_id: int, form: ProfileInput):
    save_profile(profile_values(form), environment_id)
    return list_profiles()


@app.put("/api/profiles/{environment_id}/enabled")
def toggle_profile(environment_id: int, form: ToggleInput):
    set_enabled(environment_id, form.enabled)
    return list_profiles()


@app.delete("/api/profiles/{environment_id}")
def remove_profile(environment_id: int):
    delete_profile(environment_id)
    return list_profiles()


@app.post("/api/probe")
async def probe_address(form: ProbeInput):
    profile = prepared_profile(profile_values(form), form.environment_id)
    checks = []
    if profile["environment_type"] != AI_SUITE:
        try:
            # 验证真实 Bearer 接口，登录网页返回 200 不能证明认证有效。
            with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
                response = await anyio.to_thread.run_sync(lambda: client.get(
                    profile["base_url"].rstrip("/") + "/work/auth/bootstrap",
                    headers={"Authorization": "Bearer " + profile.get("bearer_token", "")},
                ))
            ok = response.status_code == 200 and "json" in response.headers.get("content-type", "").lower()
            if ok:
                data = response.json()
                from erp_client import business_error
                ok = business_error(data) is None and data.get("code", 200) in {0, 200, "0", "200"}
            return {"ok": ok, "checks": [{"step": "灵基会话", "ok": ok,
                    "message": "会话验证成功" if ok else f"会话验证未通过（HTTP {response.status_code}），请检查 Bearer 令牌"}]}
        except (httpx.RequestError, ValueError):
            return {"ok": False, "checks": [{"step": "灵基会话", "ok": False,
                    "message": "未能取得有效会话，请检查地址、令牌及服务状态"}]}
    if not profile.get("erp_user") and not (
        profile.get("auth_mode") == "enhanced" and profile.get("enhanced_username")
    ):
        try:
            await anyio.to_thread.run_sync(check_app_credentials, profile)
            checks.append({"step": "应用凭证", "ok": True, "message": "第三方应用 ID、密钥及数据中心验证通过"})
        except (ERPError, KeyError) as exc:
            checks.append({"step": "应用凭证", "ok": False, "message": str(exc) if not isinstance(exc, KeyError) else "请填写完整的第三方应用凭证"})
        checks.append({"step": "用户认证", "ok": False,
                       "message": "请填写 ERP 用户账号并选择账号类型，填写后才能验证业务接口"})
        return {"ok": False, "checks": checks}
    try:
        await anyio.to_thread.run_sync(lambda: access_token(profile, refresh=True))
        checks.append({"step": "用户认证", "ok": True, "message": "已取得 ERP 用户访问令牌"})
    except (ERPError, KeyError) as exc:
        checks.append({"step": "用户认证", "ok": False, "message": str(exc) if not isinstance(exc, KeyError) else "请填写完整的第三方应用凭证"})
        return {"ok": False, "checks": checks}
    try:
        result = await anyio.to_thread.run_sync(lambda: list_apis(profile, "open", 1, 1))
        total = (result["body"].get("data") or {}).get("totalCount", 0)
        checks.append({"step": "OpenAPI 目录", "ok": True, "message": f"查询成功，OpenAPI 应用共有 {total} 个接口"})
    except ERPError as exc:
        checks.append({"step": "OpenAPI 目录", "ok": False, "message": str(exc)})
    if profile.get("mcp_url"):
        try:
            result = await list_tools(profile)
            checks.append({"step": "ERP MCP", "ok": True, "message": f"连接成功，读取到 {len(result['tools'])} 个工具"})
        except ValueError as exc:
            checks.append({"step": "ERP MCP", "ok": False, "message": str(exc)})
    else:
        checks.append({"step": "ERP MCP", "ok": None, "message": "未填写 MCP 地址，本次只验证 HTTP 业务接口"})
    return redact({"ok": all(item["ok"] is not False for item in checks), "checks": checks}, profile)
