"""通过在 NetBird 内网主机上运行的真实 Chromium 操作当前金蝶环境。"""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urljoin, urlunsplit

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import ToolAnnotations
from playwright.async_api import (
    BrowserContext, Frame, Page, Playwright, Error as PlaywrightError, async_playwright,
)

from environments import active_profile, database_path

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=True)
INTERACT = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)
MAX_SNAPSHOT_CHARS = 24000


def enabled(key: str) -> bool:
    return os.environ.get(key, "").strip().lower() in {"true", "1", "yes"}


def require_interaction() -> None:
    # 点击和键盘操作可能触发业务写入，不能借浏览器绕过 API 的只读设置。
    if not (enabled("LINGEE_ALLOW_WRITE") and enabled("LINGEE_BROWSER_ALLOW_INTERACTION")):
        raise ValueError("浏览器交互尚未启用。部署方须同时设置 LINGEE_ALLOW_WRITE=true 和 LINGEE_BROWSER_ALLOW_INTERACTION=true")


def origin(url: str) -> tuple[str, str, int]:
    try:
        parts = urlsplit(url)
        scheme, host, port = parts.scheme.lower(), parts.hostname, parts.port
        if scheme not in {"http", "https"} or not host or parts.username or parts.password:
            raise ValueError
        return (scheme, host.lower(), port or (443 if scheme == "https" else 80))
    except (ValueError, AttributeError):
        raise ValueError("浏览器仅允许配置的 HTTP/HTTPS 环境地址") from None


def safe_url(url: str) -> str:
    # 页面地址的查询参数和片段可能包含登录凭据，不能返回给 MCP 调用者。
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def browser_scope() -> tuple[dict, frozenset, str, str]:
    _, profile = active_profile()
    if not profile:
        raise ValueError("请先在内网主机的环境管理页启用金蝶环境")
    base = profile["base_url"]
    allowed = {origin(base)}
    for item in os.environ.get("LINGEE_BROWSER_ALLOWED_ORIGINS", "").split(","):
        if item.strip():
            candidate = urlsplit(item.strip())
            if candidate.path not in {"", "/"} or candidate.query or candidate.fragment:
                raise ValueError("LINGEE_BROWSER_ALLOWED_ORIGINS 仅允许逗号分隔的来源地址")
            allowed.add(origin(item.strip()))
    start = os.environ.get("LINGEE_BROWSER_START_URL", "").strip() or base
    if origin(start) not in allowed:
        raise ValueError("浏览器首页不属于配置的金蝶环境")
    # 账号、地址或配置环境改变后使用独立的浏览器资料目录。
    fingerprint = hashlib.sha256(repr((profile["id"], profile["name"], base, profile.get("data_center"),
                                      profile.get("erp_user"), sorted(allowed))).encode()).hexdigest()[:24]
    return profile, frozenset(allowed), start, fingerprint


class BrowserSession:
    def __init__(self, *, headed: bool | None = None):
        self._headed = headed
        self._lock = asyncio.Lock()
        self._driver: Playwright | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._scope: frozenset = frozenset()
        self._key = ""
        self._start = ""

    @property
    def lock(self) -> asyncio.Lock:
        return self._lock

    def _allowed(self, url: str) -> bool:
        try:
            return origin(url) in self._scope
        except ValueError:
            return False

    async def _close(self) -> None:
        context, driver = self._context, self._driver
        self._context = self._driver = self._page = None
        self._key = ""
        try:
            if context:
                await context.close()
        finally:
            if driver:
                await driver.stop()

    async def close(self) -> dict[str, Any]:
        async with self.lock:
            await self._close()
            return {"closed": True}

    async def _route(self, route) -> None:
        request = route.request
        # 允许正常的 CDN 和 API 资源；顶层页面、弹窗及 iframe 仅限配置来源。
        if request.is_navigation_request() and not self._allowed(request.url):
            await route.abort()
            return
        await route.continue_()

    async def _ensure(self) -> None:
        _, allowed, start, key = browser_scope()
        if self._context and self._key == key:
            return
        await self._close()
        profile_root = database_path().parent / "browser-profiles"
        profile_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        profile_dir = profile_root / key
        profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            profile_root.chmod(0o700)
            profile_dir.chmod(0o700)
        self._scope, self._key, self._start = allowed, key, start
        self._driver = await async_playwright().start()
        try:
            headless = not self._headed if self._headed is not None else not enabled("LINGEE_BROWSER_HEADED")
            options: dict[str, Any] = {
                "headless": headless,
                "viewport": {"width": 1440, "height": 900},
                "accept_downloads": False,
                "service_workers": "block",
            }
            executable = os.environ.get("LINGEE_BROWSER_EXECUTABLE", "").strip()
            if executable:
                options["executable_path"] = executable
            self._context = await self._driver.chromium.launch_persistent_context(str(profile_dir), **options)
            self._context.set_default_timeout(10000)
            self._context.set_default_navigation_timeout(20000)
            await self._context.route("**/*", self._route)
            self._context.on("page", self._on_page)
            pages = self._context.pages
            self._page = pages[-1] if pages else await self._context.new_page()
        except Exception:
            await self._close()
            raise ValueError("无法启动内网 Chromium，请检查浏览器安装、资料目录和运行账号") from None

    def _on_page(self, page: Page) -> None:
        # 金蝶可能以新页面打开业务单据。下一次操作仍会重新校验来源。
        self._page = page

    async def _active_page(self) -> Page:
        await self._ensure()
        if self._page is None or self._page.is_closed():
            pages = self._context.pages
            self._page = pages[-1] if pages else await self._context.new_page()
        if not self._allowed(self._page.url):
            raise ValueError("当前页面尚未打开或不属于已授权环境，请先调用 browser_open")
        return self._page

    async def open(self, path: str = "") -> dict[str, Any]:
        async with self.lock:
            await self._ensure()
            if not path:
                target = self._start
            else:
                if "\\" in path or path.startswith("//") or any(ord(c) < 32 for c in path):
                    raise ValueError("页面地址格式无效")
                target = urljoin(self._start, path)
            if not self._allowed(target):
                raise ValueError("禁止导航到未授权的页面来源")
            if self._page is None or self._page.is_closed() or (
                self._page.url != "about:blank" and not self._allowed(self._page.url)
            ):
                self._page = await self._context.new_page()
            try:
                await self._page.goto(target, wait_until="domcontentloaded")
            except PlaywrightError:
                raise ValueError("页面打开失败，请检查 NetBird、地址、证书及重定向来源") from None
            return await self._summary(await self._active_page())

    async def _summary(self, page: Page) -> dict[str, Any]:
        if not self._allowed(page.url):
            raise ValueError("页面跳转到了未授权来源，已停止读取")
        return {"url": safe_url(page.url), "title": await page.title(), "frames": len(page.frames)}

    async def _frame(self, page: Page, frame_index: int) -> Frame:
        if not 0 <= frame_index < len(page.frames):
            raise ValueError("页面框架索引已变化，请重新调用 browser_snapshot")
        frame = page.frames[frame_index]
        if not self._allowed(frame.url):
            raise ValueError("该页面框架不属于已授权的环境")
        return frame

    async def snapshot(self) -> dict[str, Any]:
        async with self.lock:
            page = await self._active_page()
            frames = []
            remaining = MAX_SNAPSHOT_CHARS
            for index, frame in enumerate(page.frames):
                if remaining <= 0:
                    break
                if not self._allowed(frame.url):
                    continue
                try:
                    snapshot = await frame.locator("body").aria_snapshot(timeout=5000)
                except PlaywrightError:
                    # 页面尚未装载或框架已被销毁，等待下一次截图或页面快照。
                    continue
                if not self._allowed(frame.url):
                    continue
                clipped = snapshot[:remaining]
                frames.append({"frame_index": index, "url": safe_url(frame.url),
                               "snapshot": clipped, "truncated": len(snapshot) > len(clipped)})
                remaining -= len(clipped)
            return {**await self._summary(page), "frames": frames, "truncated": remaining <= 0}

    async def screenshot(self) -> Image:
        async with self.lock:
            page = await self._active_page()
            if any(frame.url.startswith(("http://", "https://")) and not self._allowed(frame.url)
                   for frame in page.frames):
                raise ValueError("页面包含未授权来源的框架，已停止截图；请由部署方检查允许的来源")
            data = await page.screenshot(type="png", full_page=False, timeout=10000)
            if not self._allowed(page.url):
                raise ValueError("页面来源发生变化，请重新调用 browser_open")
            if len(data) > 7 * 1024 * 1024:
                raise ValueError("截图超过隧道建议大小，请缩小浏览器页面内容")
            return Image(data=data, format="png")

    async def _locator(self, page: Page, frame_index: int, role: str, name: str, css: str):
        frame = await self._frame(page, frame_index)
        if bool(css) == bool(role):
            raise ValueError("请提供 CSS 选择器，或可访问角色与名称，二者只能选一")
        if css:
            if len(css) > 1024 or ">>" in css:
                raise ValueError("CSS 选择器过长或包含不支持的链式选择器")
            locator = frame.locator("css=" + css)
        else:
            if not name or len(name) > 1024 or len(role) > 64:
                raise ValueError("请依据页面快照提供角色和可访问名称")
            locator = frame.get_by_role(role, name=name, exact=True)
        count = await locator.count()
        if count != 1:
            raise ValueError(f"选择器命中 {count} 个元素，请重新读取页面并缩小选择范围")
        return frame, locator

    async def interact(self, action: str, *, frame_index: int = 0, role: str = "",
                       name: str = "", css: str = "", value: str = "") -> dict[str, Any]:
        require_interaction()
        async with self.lock:
            page = await self._active_page()
            frame, locator = await self._locator(page, frame_index, role, name, css)
            try:
                if action == "click":
                    await locator.click()
                elif action == "fill":
                    if len(value) > 10000:
                        raise ValueError("输入内容超过 10000 字符")
                    kind = (await locator.get_attribute("type") or "").lower()
                    autocomplete = (await locator.get_attribute("autocomplete") or "").lower()
                    if kind == "password" or any(word in autocomplete for word in ("password", "one-time-code")):
                        raise ValueError("请在内网主机的本地浏览器登录；不通过 MCP 输入密码或验证码")
                    await locator.fill(value)
                elif action == "press":
                    if value not in {"Enter", "Escape", "Tab", "ArrowUp", "ArrowDown", "ArrowLeft",
                                     "ArrowRight", "Home", "End", "Space", "Backspace", "Delete"}:
                        raise ValueError("不支持此按键")
                    await locator.press(value)
                elif action == "select":
                    await locator.select_option(label=value)
                else:
                    raise ValueError("不支持此界面操作")
            except PlaywrightError:
                raise ValueError("界面操作未完成，请重新读取页面元素及当前状态") from None
            if not self._allowed(frame.url):
                return {"navigated": True, **await self._summary(await self._active_page())}
            return await self._summary(await self._active_page())

    async def scroll(self, pixels: int = 600) -> dict[str, Any]:
        if not -3000 <= pixels <= 3000:
            raise ValueError("滚动距离必须在 -3000 到 3000 像素之间")
        async with self.lock:
            page = await self._active_page()
            await page.mouse.wheel(0, pixels)
            return await self._summary(page)


def register_browser_tools(mcp: FastMCP) -> BrowserSession:
    session = BrowserSession()

    @mcp.tool(annotations=READ)
    async def browser_open(path: str = "") -> dict[str, Any]:
        """打开当前启用的金蝶环境页面；path 可为同一授权来源的地址或相对路径。"""
        return await session.open(path)

    @mcp.tool(annotations=READ)
    async def browser_snapshot() -> dict[str, Any]:
        """读取已打开页面的可访问元素、框架索引和文本，用于定位界面控件。"""
        return await session.snapshot()

    @mcp.tool(annotations=READ)
    async def browser_screenshot() -> Image:
        """获取当前浏览器视口的真实 PNG 截图。"""
        return await session.screenshot()

    @mcp.tool(annotations=INTERACT)
    async def browser_click(role: str = "", name: str = "", css: str = "", frame_index: int = 0) -> dict[str, Any]:
        """点击页面快照中发现的一个控件；可能提交业务变更，须明确授权。"""
        return await session.interact("click", role=role, name=name, css=css, frame_index=frame_index)

    @mcp.tool(annotations=INTERACT)
    async def browser_fill(value: str, role: str = "", name: str = "", css: str = "", frame_index: int = 0) -> dict[str, Any]:
        """填写普通业务输入框，不用于输入密码或验证码。"""
        return await session.interact("fill", role=role, name=name, css=css, frame_index=frame_index, value=value)

    @mcp.tool(annotations=INTERACT)
    async def browser_press(key: str, role: str = "", name: str = "", css: str = "", frame_index: int = 0) -> dict[str, Any]:
        """对页面控件执行有限的键盘按键，例如 Enter、Tab、Escape。"""
        return await session.interact("press", role=role, name=name, css=css, frame_index=frame_index, value=key)

    @mcp.tool(annotations=INTERACT)
    async def browser_select(label: str, role: str = "", name: str = "", css: str = "", frame_index: int = 0) -> dict[str, Any]:
        """根据可见选项文本选择原生下拉框的选项。"""
        return await session.interact("select", role=role, name=name, css=css, frame_index=frame_index, value=label)

    @mcp.tool(annotations=READ)
    async def browser_scroll(pixels: int = 600) -> dict[str, Any]:
        """滚动当前页面视口。"""
        return await session.scroll(pixels)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    async def browser_close() -> dict[str, Any]:
        """关闭本次内网浏览器会话，保留本机浏览器登录资料供重新打开。"""
        return await session.close()

    return session


async def local_login() -> None:
    """部署主机的本地交互入口，不将登录数据转发给 ChatGPT。"""
    session = BrowserSession(headed=True)
    try:
        await session.open()
        await asyncio.to_thread(input, "请在打开的浏览器完成金蝶登录，然后按 Enter 关闭并保存会话：")
    finally:
        await session.close()


if __name__ == "__main__":
    asyncio.run(local_login())
