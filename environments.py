"""ERP 环境及当前选择。管理页和插件进程读取同一份 SQLite 数据。"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet


# 环境标识固定存入数据库，显示文案可以独立调整。
AI_SUITE = "ai_suite"
LINGEE_BEARER = "lingee_bearer"
# 空字符串表示编辑时保留已保存的凭证。
SECRET_FIELDS = ("client_secret", "gateway_identity", "bearer_token", "mcp_token")


def checked_url(value: str) -> str:
    value = value.strip()
    try:
        url = urlsplit(value)
        valid = (
            url.scheme in {"http", "https"} and url.hostname and
            not (url.username or url.password or url.fragment or url.query) and
            not any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in value)
        )
        # 显式读取端口，拒绝非法端口和超出范围的端口。
        url.port
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("请输入完整的 HTTP 或 HTTPS 地址，地址中不能包含账号、密码、查询参数或片段")
    return value


def _credentials(data: dict | bytes) -> dict | bytes:
    """Windows 使用当前用户的 DPAPI，其他系统使用管理员提供的 Fernet 密钥。"""

    encrypt = isinstance(data, dict)
    payload = json.dumps(data, ensure_ascii=False).encode() if encrypt else data
    if sys.platform == "win32":
        import win32crypt

        result = (
            win32crypt.CryptProtectData(payload, "Lingee ERP", None, None, None, 1)
            if encrypt else win32crypt.CryptUnprotectData(payload, None, None, None, 1)[1]
        )
    else:
        key = os.environ.get("LINGEE_CONFIG_KEY", "")
        if not key:
            raise ValueError("请在服务端设置 LINGEE_CONFIG_KEY，以便加密 ERP 凭证")
        cipher = Fernet(key.encode())
        result = cipher.encrypt(payload) if encrypt else cipher.decrypt(payload)
    return result if encrypt else json.loads(result)


def database_path() -> Path:
    """管理页和插件使用同一个配置位置。"""
    default_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home().joinpath(".config"))
    return Path(os.environ.get("LINGEE_CONFIG_DB") or default_dir / "LingeeChatGPTPlugin" / "environments.sqlite3").resolve()


@contextmanager
def _database(*, write: bool = False):
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS environments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL COLLATE NOCASE UNIQUE,
                base_url TEXT NOT NULL,
                environment_type TEXT NOT NULL,
                data_center TEXT NOT NULL,
                client_id TEXT NOT NULL,
                mcp_url TEXT NOT NULL,
                erp_user TEXT NOT NULL DEFAULT '',
                erp_user_type TEXT NOT NULL DEFAULT 'Mobile',
                mcp_transport TEXT NOT NULL DEFAULT 'streamable-http',
                auth_mode TEXT NOT NULL DEFAULT 'auto',
                enhanced_username TEXT NOT NULL DEFAULT '',
                secrets BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS selection (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                environment_id INTEGER REFERENCES environments(id) ON DELETE SET NULL
            );
        """)
        # 旧版配置补齐认证选项，已有密钥、账号和启用状态继续保留。
        columns = {row["name"] for row in db.execute("PRAGMA table_info(environments)")}
        if write or not {"erp_user", "erp_user_type", "mcp_transport", "auth_mode", "enhanced_username"} <= columns:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(environments)")}
            for name, declaration in (
                ("erp_user", "TEXT NOT NULL DEFAULT ''"),
                ("erp_user_type", "TEXT NOT NULL DEFAULT 'Mobile'"),
                ("mcp_transport", "TEXT NOT NULL DEFAULT 'streamable-http'"),
                ("auth_mode", "TEXT NOT NULL DEFAULT 'auto'"),
                ("enhanced_username", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE environments ADD COLUMN {name} {declaration}")
        with db:
            yield db
    finally:
        db.close()


def _selected_id(db: sqlite3.Connection) -> int | None:
    row = db.execute("SELECT environment_id FROM selection WHERE id = 1").fetchone()
    return row["environment_id"] if row else None


def _set_selection(db: sqlite3.Connection, environment_id: int | None) -> None:
    db.execute("""
        INSERT INTO selection (id, environment_id) VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET environment_id = excluded.environment_id
    """, (environment_id,))


def _get_row(db: sqlite3.Connection, environment_id: int) -> sqlite3.Row:
    row = db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,)).fetchone()
    if row is None:
        raise LookupError("找不到该环境，请刷新环境列表")
    return row


def _public(row: sqlite3.Row, active_id: int | None) -> dict:
    fields = ("id", "name", "base_url", "environment_type", "data_center", "client_id", "mcp_url",
              "erp_user", "erp_user_type", "mcp_transport", "auth_mode", "enhanced_username")
    return {**{field: row[field] for field in fields}, "enabled": row["id"] == active_id}


def list_profiles() -> dict:
    with _database() as db:
        rows = db.execute("""
            SELECT environments.*, selection.environment_id AS active_id
            FROM environments LEFT JOIN selection ON selection.id = 1
            ORDER BY environments.id
        """).fetchall()
        return {"profiles": [_public(row, row["active_id"]) for row in rows]}


def active_profile(*, include_credentials: bool = False) -> tuple[bool, dict | None]:
    with _database() as db:
        row = db.execute("""
            SELECT environments.* FROM selection
            LEFT JOIN environments ON environments.id = selection.environment_id
            WHERE selection.id = 1
        """).fetchone()
        if row is None or row["id"] is None:
            return row is not None, None
        profile = _public(row, row["id"])
        if include_credentials:
            profile.update(_credentials(row["secrets"]))
        return True, profile


def prepared_profile(values: dict, environment_id: int | None = None) -> dict:
    """为未保存表单补齐原有密钥，测试连接不会写入配置或切换环境。"""
    result = dict(values)
    if environment_id is not None:
        with _database() as db:
            previous = _get_row(db, environment_id)
            # 旧页面未提交新字段时，测试继续使用已经保存的认证选择。
            for field in ("auth_mode", "enhanced_username"):
                result.setdefault(field, previous[field])
            if (previous["environment_type"] == result["environment_type"] and
                    previous["base_url"].rstrip("/") == result["base_url"].rstrip("/")):
                secrets = _credentials(previous["secrets"])
                for field in SECRET_FIELDS:
                    if field == "mcp_token" and previous["mcp_url"] != result.get("mcp_url", ""):
                        continue
                    if not result.get(field):
                        result[field] = secrets.get(field, "")
    return result


def save_profile(values: dict, environment_id: int | None = None) -> None:
    values = dict(values)
    values.setdefault("erp_user", "")
    values.setdefault("erp_user_type", "Mobile")
    values.setdefault("mcp_transport", "streamable-http")
    # 自动识别只在 ERP 明确要求增强认证时切换接口；增强用户名与手机号分开保存。
    with _database(write=True) as db:
        previous = _get_row(db, environment_id) if environment_id is not None else None
        values.setdefault("auth_mode", previous["auth_mode"] if previous else "auto")
        values.setdefault("enhanced_username", previous["enhanced_username"] if previous else "")
        if values["auth_mode"] not in {"auto", "normal", "enhanced"}:
            raise ValueError("认证方式请选择自动识别、普通 Token 或增强 Token")
        secrets = (
            dict(_credentials(previous["secrets"]))
            if previous and previous["environment_type"] == values["environment_type"]
            and previous["base_url"].rstrip("/") == values["base_url"].rstrip("/") else {}
        )
        for field in SECRET_FIELDS:
            if values[field]:
                secrets[field] = values[field]
        ai_suite = values["environment_type"] == AI_SUITE
        if ai_suite and not all((values["data_center"], values["client_id"],
                                 secrets.get("client_secret"), secrets.get("gateway_identity"))):
            raise ValueError("请填写数据中心、第三方应用 ID、第三方应用密钥和网关标识")
        if not ai_suite and not secrets.get("bearer_token"):
            raise ValueError("请填写灵基 Bearer 令牌")
        values["data_center"] = values["data_center"] if ai_suite else ""
        values["client_id"] = values["client_id"] if ai_suite else ""
        values["mcp_url"] = values["mcp_url"] if ai_suite else ""
        if not ai_suite:
            secrets = {"bearer_token": secrets["bearer_token"]}
        else:
            secrets.pop("bearer_token", None)
            changed_mcp_address = previous and previous["mcp_url"] != values["mcp_url"]
            if not values["mcp_url"] or (changed_mcp_address and not values["mcp_token"]):
                secrets.pop("mcp_token", None)
        values["secrets"] = _credentials(secrets)
        try:
            if environment_id is None:
                cursor = db.execute("""
                    INSERT INTO environments
                    (name, base_url, environment_type, data_center, client_id, mcp_url,
                     erp_user, erp_user_type, mcp_transport, auth_mode, enhanced_username, secrets)
                    VALUES (:name, :base_url, :environment_type, :data_center, :client_id, :mcp_url,
                            :erp_user, :erp_user_type, :mcp_transport, :auth_mode, :enhanced_username, :secrets)
                """, values)
                environment_id = cursor.lastrowid
                # 首次配置后，关闭所有环境时也不会回到旧的进程环境变量。
                db.execute("INSERT OR IGNORE INTO selection (id, environment_id) VALUES (1, NULL)")
            else:
                db.execute("""
                    UPDATE environments SET name = :name, base_url = :base_url,
                    environment_type = :environment_type, data_center = :data_center,
                    client_id = :client_id, mcp_url = :mcp_url, secrets = :secrets,
                    erp_user = :erp_user, erp_user_type = :erp_user_type, mcp_transport = :mcp_transport,
                    auth_mode = :auth_mode, enhanced_username = :enhanced_username
                    WHERE id = :id
                """, {**values, "id": environment_id})
        except sqlite3.IntegrityError as exc:
            raise ValueError("已存在同名环境，请换一个环境名") from exc
        _toggle(db, environment_id, values["enabled"])


def _toggle(db: sqlite3.Connection, environment_id: int, enabled: bool | None) -> None:
    if enabled is True:
        _set_selection(db, environment_id)
    elif enabled is False and _selected_id(db) == environment_id:
        _set_selection(db, None)


def set_enabled(environment_id: int, enabled: bool) -> None:
    with _database(write=True) as db:
        _get_row(db, environment_id)
        _toggle(db, environment_id, enabled)


def select_profile(name: str, enabled: bool = True) -> dict:
    """按环境名切换，返回不含凭证的结果。"""
    if not name.strip():
        raise ValueError("请指定要切换的环境名")
    with _database(write=True) as db:
        row = db.execute("SELECT * FROM environments WHERE name = ? COLLATE NOCASE", (name.strip(),)).fetchone()
        if row is None:
            raise ValueError(f"没有找到环境“{name.strip()}”，请先查看环境列表")
        _toggle(db, row["id"], enabled)
        return _public(row, _selected_id(db))


def delete_profile(environment_id: int) -> None:
    with _database(write=True) as db:
        _get_row(db, environment_id)
        db.execute("DELETE FROM environments WHERE id = ?", (environment_id,))
