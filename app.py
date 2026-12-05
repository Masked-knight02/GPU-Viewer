from __future__ import annotations

import argparse
import copy
import json
import math
import os
import signal
import socket
import sys
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from ssh_monitor import MonitorService, format_ssh_command, parse_local_ssh_config, parse_ssh_command

APP_VERSION = "1.0.0"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_BODY_BYTES = 1024 * 1024  # 1 MiB
BASE_DIR = Path(__file__).resolve().parent

DEFAULT_SETTINGS: dict[str, Any] = {
    "idle_vram_percent": 10,
    "idle_util_percent": 10,
    "high_temp_c": 80,
    "busy_threshold_percent": 80,
    "refresh_interval_sec": 10,
    "notify_on_idle": False,
    "sound_on_idle": False,
}

MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}

SENSITIVE_FILENAMES: set[str] = {
    "servers.json",
    "servers.example.json",
    "requirements.txt",
    "api_contract.md",
    "项目说明文档.md",
    "启动_windows.bat",
    "启动_macos.command",
    ".gitignore",
}

SENSITIVE_SUFFIXES: tuple[str, ...] = (".py", ".pyc", ".pyo", ".bat", ".command", ".json", ".md")


class ValidationError(Exception):
    def __init__(self, code: str, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = int(status)


def _is_int_not_bool(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number_not_bool(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _normalize_settings(raw: Any) -> dict[str, Any]:
    result = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return result

    for key, lo, hi in (
        ("idle_vram_percent", 0, 100),
        ("idle_util_percent", 0, 100),
        ("busy_threshold_percent", 0, 100),
        ("high_temp_c", 0, 150),
    ):
        val = raw.get(key)
        if _is_number_not_bool(val):
            fval = float(val)
            if math.isfinite(fval) and lo <= fval <= hi:
                result[key] = int(fval) if fval.is_integer() else round(fval, 1)

    refresh = raw.get("refresh_interval_sec")
    if _is_int_not_bool(refresh) and 0 <= refresh <= 3600:
        result["refresh_interval_sec"] = int(refresh)

    for bkey in ("notify_on_idle", "sound_on_idle"):
        bval = raw.get(bkey)
        if isinstance(bval, bool):
            result[bkey] = bval

    return result


def _normalize_loaded_server(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    host = str(raw.get("host", "") or "").strip()
    username = str(raw.get("username", "") or "").strip()
    if not host or not username:
        return None

    raw_port = raw.get("port", 22)
    try:
        port = int(raw_port) if not isinstance(raw_port, bool) else 22
    except (TypeError, ValueError):
        port = 22
    if not (1 <= port <= 65535):
        port = 22

    srv_id = str(raw.get("id", "") or "").strip()
    if not srv_id:
        srv_id = f"srv_{uuid.uuid4().hex[:10]}"

    name = str(raw.get("name", "") or "").strip() or host
    group = str(raw.get("group", "") or "").strip() or "默认分组"
    auth_type = str(raw.get("auth_type", "password") or "password").strip().lower()
    if auth_type not in ("password", "key"):
        auth_type = "password"

    password = raw.get("password", "")
    password_str = "" if password is None else str(password)
    key_path = raw.get("key_path", "")
    key_path_str = "" if key_path is None else str(key_path).strip()
    key_passphrase = raw.get("key_passphrase", "")
    key_passphrase_str = "" if key_passphrase is None else str(key_passphrase)

    return {
        "id": srv_id,
        "name": name,
        "group": group,
        "host": host,
        "port": port,
        "username": username,
        "auth_type": auth_type,
        "password": password_str,
        "key_path": key_path_str,
        "key_passphrase": key_passphrase_str,
    }


def to_public_server(srv: dict[str, Any]) -> dict[str, Any]:
    port = int(srv["port"])
    return {
        "id": srv["id"],
        "name": srv["name"],
        "group": srv.get("group", "默认分组") or "默认分组",
        "host": srv["host"],
        "port": port,
        "username": srv["username"],
        "auth_type": srv.get("auth_type", "password"),
        "has_password": bool(srv.get("password")),
        "key_path": srv.get("key_path", ""),
        "has_key_passphrase": bool(srv.get("key_passphrase")),
        "ssh_command": format_ssh_command(srv["host"], port, srv["username"]),
    }


class ConfigStore:
    def __init__(self, config_path: Path | str) -> None:
        self.config_path = Path(config_path)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load_or_init()

    def _default_payload(self) -> dict[str, Any]:
        return {
            "settings": dict(DEFAULT_SETTINGS),
            "servers": [],
        }

    def _save_locked(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.config_path.parent),
                prefix=".servers.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = tmp_file.name
                tmp_file.write(payload)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self.config_path)
        except Exception:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            raise

    def _load_or_init(self) -> dict[str, Any]:
        with self._lock:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.config_path.exists():
                default_data = self._default_payload()
                self._save_locked(default_data)
                return default_data

            try:
                raw = self.config_path.read_text(encoding="utf-8-sig")
            except OSError as exc:
                print(
                    f"[警告] 无法读取配置文件 {self.config_path}: {exc}，将使用默认内存配置。",
                    file=sys.stderr,
                )
                return self._default_payload()

            if not raw.strip():
                default_data = self._default_payload()
                self._save_locked(default_data)
                return default_data

            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                print(
                    f"[警告] 配置文件 {self.config_path} JSON 格式损坏 ({exc})，已回退至默认配置。",
                    file=sys.stderr,
                )
                return self._default_payload()

            if not isinstance(parsed, dict):
                print(
                    f"[警告] 配置文件 {self.config_path} 根节点必须是 JSON 对象，已回退至默认配置。",
                    file=sys.stderr,
                )
                return self._default_payload()

            settings = _normalize_settings(parsed.get("settings"))
            raw_servers = parsed.get("servers")
            servers: list[dict[str, Any]] = []
            if isinstance(raw_servers, list):
                for item in raw_servers:
                    normalized = _normalize_loaded_server(item)
                    if normalized is not None:
                        servers.append(normalized)

            return {
                "settings": settings,
                "servers": servers,
            }

    def get_snapshot(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._data["servers"]), copy.deepcopy(self._data["settings"])

    def get_server_count(self) -> int:
        with self._lock:
            return len(self._data["servers"])

    def list_servers_public(self) -> list[dict[str, Any]]:
        with self._lock:
            return [to_public_server(srv) for srv in self._data["servers"]]

    def get_server_raw(self, server_id: str) -> dict[str, Any] | None:
        with self._lock:
            for srv in self._data["servers"]:
                if srv["id"] == server_id:
                    return copy.deepcopy(srv)
            return None

    def add_server(self, fields: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            entry = {
                "id": f"srv_{uuid.uuid4().hex[:10]}",
                "name": fields["name"],
                "group": fields["group"],
                "host": fields["host"],
                "port": fields["port"],
                "username": fields["username"],
                "auth_type": fields["auth_type"],
                "password": fields["password"],
                "key_path": fields["key_path"],
                "key_passphrase": fields["key_passphrase"],
            }
            new_servers = copy.deepcopy(self._data["servers"])
            new_servers.append(entry)
            new_data = {
                "settings": copy.deepcopy(self._data["settings"]),
                "servers": new_servers,
            }
            self._save_locked(new_data)
            self._data = new_data
            return to_public_server(entry)

    def update_server(self, server_id: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            new_servers = copy.deepcopy(self._data["servers"])
            target_idx = -1
            for idx, srv in enumerate(new_servers):
                if srv["id"] == server_id:
                    target_idx = idx
                    break
            if target_idx < 0:
                return None

            current = dict(new_servers[target_idx])
            for key in ("name", "group", "host", "port", "username", "auth_type", "key_path"):
                if key in patch:
                    current[key] = patch[key]

            # Preserve existing plaintext secrets unless a non-empty string is explicitly provided
            for secret_key in ("password", "key_passphrase"):
                if secret_key in patch:
                    val = patch[secret_key]
                    if isinstance(val, str) and val != "":
                        current[secret_key] = val

            if current["auth_type"] == "key" and not str(current.get("key_path", "")).strip():
                raise ValidationError("VALIDATION_ERROR", "选择私钥认证时，私钥路径 key_path 不能为空")

            new_servers[target_idx] = current
            new_data = {
                "settings": copy.deepcopy(self._data["settings"]),
                "servers": new_servers,
            }
            self._save_locked(new_data)
            self._data = new_data
            return to_public_server(current)

    def delete_server(self, server_id: str) -> bool:
        with self._lock:
            new_servers = [copy.deepcopy(srv) for srv in self._data["servers"] if srv["id"] != server_id]
            if len(new_servers) == len(self._data["servers"]):
                return False
            new_data = {
                "settings": copy.deepcopy(self._data["settings"]),
                "servers": new_servers,
            }
            self._save_locked(new_data)
            self._data = new_data
            return True

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data["settings"])

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            updated = copy.deepcopy(self._data["settings"])
            updated.update(patch)
            new_data = {
                "settings": updated,
                "servers": copy.deepcopy(self._data["servers"]),
            }
            self._save_locked(new_data)
            self._data = new_data
            return copy.deepcopy(updated)


def _validate_non_empty_str(value: Any, field_name: str, no_whitespace: bool = False) -> str:
    if not isinstance(value, str):
        raise ValidationError("VALIDATION_ERROR", f"字段 {field_name} 必须为字符串")
    cleaned = value.strip()
    if not cleaned:
        raise ValidationError("VALIDATION_ERROR", f"字段 {field_name} 不能为空")
    if no_whitespace and any(ch.isspace() for ch in cleaned):
        raise ValidationError("VALIDATION_ERROR", f"字段 {field_name} 不能包含空白字符")
    return cleaned


def _validate_port(value: Any) -> int:
    if not _is_int_not_bool(value):
        raise ValidationError("VALIDATION_ERROR", "字段 port 必须为 1-65535 之间的整数")
    if not (1 <= value <= 65535):
        raise ValidationError("VALIDATION_ERROR", "字段 port 超出有效范围 (1-65535)")
    return int(value)


def validate_create_server_payload(payload: dict[str, Any]) -> dict[str, Any]:
    name = _validate_non_empty_str(payload.get("name"), "name")
    host = _validate_non_empty_str(payload.get("host"), "host", no_whitespace=True)
    username = _validate_non_empty_str(payload.get("username"), "username", no_whitespace=True)

    raw_port = payload.get("port", 22)
    port = 22 if raw_port is None else _validate_port(raw_port)

    raw_group = payload.get("group", "默认分组")
    if raw_group is None:
        group = "默认分组"
    elif isinstance(raw_group, str):
        group = raw_group.strip() or "默认分组"
    else:
        raise ValidationError("VALIDATION_ERROR", "字段 group 必须为字符串")

    raw_auth = payload.get("auth_type", "password")
    if not isinstance(raw_auth, str):
        raise ValidationError("VALIDATION_ERROR", "字段 auth_type 必须为字符串")
    auth_type = raw_auth.strip().lower()
    if auth_type not in ("password", "key"):
        raise ValidationError("VALIDATION_ERROR", "字段 auth_type 仅支持 'password' 或 'key'")

    raw_pwd = payload.get("password", "")
    if raw_pwd is None:
        password = ""
    elif isinstance(raw_pwd, str):
        password = raw_pwd
    else:
        raise ValidationError("VALIDATION_ERROR", "字段 password 必须为字符串")

    raw_key_path = payload.get("key_path", "")
    if raw_key_path is None:
        key_path = ""
    elif isinstance(raw_key_path, str):
        key_path = raw_key_path.strip()
    else:
        raise ValidationError("VALIDATION_ERROR", "字段 key_path 必须为字符串")

    if auth_type == "key" and not key_path:
        raise ValidationError("VALIDATION_ERROR", "选择私钥认证时，私钥路径 key_path 不能为空")

    raw_passphrase = payload.get("key_passphrase", "")
    if raw_passphrase is None:
        key_passphrase = ""
    elif isinstance(raw_passphrase, str):
        key_passphrase = raw_passphrase
    else:
        raise ValidationError("VALIDATION_ERROR", "字段 key_passphrase 必须为字符串")

    return {
        "name": name,
        "group": group,
        "host": host,
        "port": port,
        "username": username,
        "auth_type": auth_type,
        "password": password,
        "key_path": key_path,
        "key_passphrase": key_passphrase,
    }


def validate_update_server_payload(payload: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    if "name" in payload:
        patch["name"] = _validate_non_empty_str(payload["name"], "name")
    if "host" in payload:
        patch["host"] = _validate_non_empty_str(payload["host"], "host", no_whitespace=True)
    if "username" in payload:
        patch["username"] = _validate_non_empty_str(payload["username"], "username", no_whitespace=True)
    if "port" in payload:
        patch["port"] = _validate_port(payload["port"])
    if "group" in payload:
        raw_group = payload["group"]
        if raw_group is None:
            patch["group"] = "默认分组"
        elif isinstance(raw_group, str):
            patch["group"] = raw_group.strip() or "默认分组"
        else:
            raise ValidationError("VALIDATION_ERROR", "字段 group 必须为字符串")
    if "auth_type" in payload:
        raw_auth = payload["auth_type"]
        if not isinstance(raw_auth, str):
            raise ValidationError("VALIDATION_ERROR", "字段 auth_type 必须为字符串")
        auth_type = raw_auth.strip().lower()
        if auth_type not in ("password", "key"):
            raise ValidationError("VALIDATION_ERROR", "字段 auth_type 仅支持 'password' 或 'key'")
        patch["auth_type"] = auth_type
    if "password" in payload:
        raw_pwd = payload["password"]
        if raw_pwd is not None and not isinstance(raw_pwd, str):
            raise ValidationError("VALIDATION_ERROR", "字段 password 必须为字符串或 null")
        patch["password"] = raw_pwd
    if "key_path" in payload:
        raw_kp = payload["key_path"]
        if raw_kp is None:
            patch["key_path"] = ""
        elif isinstance(raw_kp, str):
            patch["key_path"] = raw_kp.strip()
        else:
            raise ValidationError("VALIDATION_ERROR", "字段 key_path 必须为字符串")
    if "key_passphrase" in payload:
        raw_pp = payload["key_passphrase"]
        if raw_pp is not None and not isinstance(raw_pp, str):
            raise ValidationError("VALIDATION_ERROR", "字段 key_passphrase 必须为字符串或 null")
        patch["key_passphrase"] = raw_pp
    return patch


def validate_settings_payload(payload: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    numeric_bounds = {
        "idle_vram_percent": (0, 100),
        "idle_util_percent": (0, 100),
        "busy_threshold_percent": (0, 100),
        "high_temp_c": (0, 150),
    }
    for key, (lo, hi) in numeric_bounds.items():
        if key in payload:
            val = payload[key]
            if not _is_number_not_bool(val):
                raise ValidationError("VALIDATION_ERROR", f"字段 {key} 必须为数值")
            fval = float(val)
            if not math.isfinite(fval) or not (lo <= fval <= hi):
                raise ValidationError("VALIDATION_ERROR", f"字段 {key} 必须在 {lo}-{hi} 之间")
            patch[key] = int(fval) if fval.is_integer() else round(fval, 1)

    if "refresh_interval_sec" in payload:
        val = payload["refresh_interval_sec"]
        if not _is_int_not_bool(val):
            raise ValidationError("VALIDATION_ERROR", "字段 refresh_interval_sec 必须为整数")
        if not (0 <= val <= 3600):
            raise ValidationError("VALIDATION_ERROR", "字段 refresh_interval_sec 必须在 0-3600 之间")
        patch["refresh_interval_sec"] = int(val)

    for bkey in ("notify_on_idle", "sound_on_idle"):
        if bkey in payload:
            bval = payload[bkey]
            if not isinstance(bval, bool):
                raise ValidationError("VALIDATION_ERROR", f"字段 {bkey} 必须为布尔值")
            patch[bkey] = bval

    return patch


def build_status_response(raw_poll: Any, settings: dict[str, Any]) -> dict[str, Any]:
    if isinstance(raw_poll, dict) and "servers" in raw_poll:
        servers_raw = raw_poll.get("servers") or []
    elif isinstance(raw_poll, list):
        servers_raw = raw_poll
    else:
        servers_raw = []

    servers_out: list[dict[str, Any]] = []
    for srv in servers_raw:
        if not isinstance(srv, dict):
            continue
        gpus = srv.get("gpus")
        gpus_list = list(gpus) if isinstance(gpus, list) else []
        host = str(srv.get("host", "") or "")
        port = int(srv.get("port") or 22)
        username = str(srv.get("username", "") or "")
        idle_count = srv.get("idle_gpus")
        if not isinstance(idle_count, int):
            idle_count = sum(1 for g in gpus_list if g.get("status") == "idle")
        total_count = srv.get("total_gpus")
        if not isinstance(total_count, int):
            total_count = len(gpus_list)

        servers_out.append(
            {
                "id": str(srv.get("id", "")),
                "name": str(srv.get("name", host)),
                "group": str(srv.get("group", "默认分组") or "默认分组"),
                "host": host,
                "port": port,
                "username": username,
                "ssh_command": str(srv.get("ssh_command") or format_ssh_command(host, port, username)),
                "online": bool(srv.get("online", False)),
                "latency_ms": srv.get("latency_ms"),
                "error": srv.get("error"),
                "idle_gpus": idle_count,
                "total_gpus": total_count,
                "host_metrics": srv.get("host_metrics"),
                "gpus": gpus_list,
            }
        )

    total_servers = len(servers_out)
    online_servers = sum(1 for s in servers_out if s["online"])
    offline_servers = total_servers - online_servers

    all_gpus = [g for s in servers_out for g in s["gpus"]]
    total_gpus = len(all_gpus)
    idle_gpus = sum(1 for g in all_gpus if g.get("status") == "idle")
    busy_gpus = sum(1 for g in all_gpus if g.get("status") != "idle")
    high_temp_gpus = sum(1 for g in all_gpus if g.get("status") == "hot")

    if total_servers == 0 or online_servers == 0:
        cluster_mood = "all_offline"
    elif high_temp_gpus > 0:
        cluster_mood = "high_temp"
    elif idle_gpus > 0:
        cluster_mood = "idle_available"
    else:
        cluster_mood = "training"

    return {
        "ok": True,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "settings": dict(settings),
        "summary": {
            "total_servers": total_servers,
            "online_servers": online_servers,
            "offline_servers": offline_servers,
            "total_gpus": total_gpus,
            "idle_gpus": idle_gpus,
            "busy_gpus": busy_gpus,
            "high_temp_gpus": high_temp_gpus,
            "cluster_mood": cluster_mood,
        },
        "servers": servers_out,
    }


@dataclass
class AppContext:
    config_store: ConfigStore
    monitor_service: MonitorService
    root_dir: Path
    web_dir: Path


class GPUViewerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        ctx: AppContext,
    ) -> None:
        self.ctx = ctx
        super().__init__(server_address, RequestHandlerClass)

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class GPUViewerRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console clean while still surfacing explicit server warnings separately
        return

    @property
    def ctx(self) -> AppContext:
        return self.server.ctx  # type: ignore[attr-defined]

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        cache_control: str,
    ) -> None:
        raw_cl = self.headers.get("Content-Length")
        has_unconsumed_body = (
            raw_cl is not None and raw_cl.strip() not in ("", "0")
        ) or self.headers.get("Transfer-Encoding") is not None
        if not getattr(self, "_body_consumed", False) and has_unconsumed_body:
            self.close_connection = True

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if getattr(self, "command", None) != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body, "no-store")

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(
            status,
            {
                "ok": False,
                "error": {
                    "code": code,
                    "message": message,
                },
            },
        )

    def _send_file(self, file_path: Path) -> None:
        if not file_path.is_file():
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "请求的静态资源不存在")
            return
        try:
            data = file_path.read_bytes()
        except OSError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "无法读取静态资源")
            return

        ext = file_path.suffix.lower()
        content_type = MIME_TYPES.get(ext, "application/octet-stream")
        cache_control = "public, max-age=3600" if ext in (".woff2", ".woff", ".ttf", ".jpg", ".jpeg", ".png") else "no-cache"
        self._send_bytes(HTTPStatus.OK, content_type, data, cache_control)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
            raise ValidationError("INVALID_JSON", "请求体不能为空，需要 JSON 对象")
        try:
            length = int(raw_len)
        except ValueError as exc:
            self.close_connection = True
            raise ValidationError("INVALID_JSON", "无效的 Content-Length 请求头") from exc

        if length <= 0:
            if length < 0:
                self.close_connection = True
            raise ValidationError("INVALID_JSON", "请求体不能为空，需要 JSON 对象")
        if length > MAX_BODY_BYTES:
            self.close_connection = True
            raise ValidationError("VALIDATION_ERROR", f"请求体过大（超过 {MAX_BODY_BYTES} 字节限制）")

        raw_bytes = self.rfile.read(length)
        if len(raw_bytes) < length:
            self.close_connection = True
            raise ValidationError("INVALID_JSON", "请求体读取不完整")
        self._body_consumed = True
        try:
            text = raw_bytes.decode("utf-8")
            parsed = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationError("INVALID_JSON", f"JSON 解析失败: {exc}") from exc

        if not isinstance(parsed, dict):
            raise ValidationError("INVALID_JSON", "请求体必须为 JSON 对象")
        return parsed

    def _check_path_security(self, raw_path: str) -> str | None:
        lower_raw = raw_path.lower()
        if "\x00" in raw_path or "%00" in lower_raw:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PATH", "请求路径包含非法空字节")
            return None

        if "\\" in raw_path or "%5c" in lower_raw:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止访问包含反斜杠的路径")
            return None

        if "%2e%2e" in lower_raw:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止路径穿越访问")
            return None

        decoded = unquote(raw_path)
        if "\x00" in decoded:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "INVALID_PATH", "请求路径包含非法空字节")
            return None
        if "\\" in decoded:
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止访问包含反斜杠的路径")
            return None

        segments = [seg for seg in decoded.split("/") if seg != ""]
        if any(seg == ".." for seg in segments):
            self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止路径穿越访问")
            return None

        if not decoded.startswith("/api/"):
            decoded_lower = decoded.lower()
            if any(seg.startswith(".") for seg in segments):
                self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止访问隐藏文件或目录")
                return None
            if any(seg.lower() in SENSITIVE_FILENAMES for seg in segments):
                self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止访问受保护的配置或项目文件")
                return None
            if decoded_lower.endswith(SENSITIVE_SUFFIXES):
                self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止访问受保护的源代码或配置文件")
                return None

        return decoded

    def _handle_static(self, decoded_path: str) -> None:
        web_dir = self.ctx.web_dir
        root_dir = self.ctx.root_dir

        if decoded_path in ("/", "/index.html", "/web/index.html"):
            self._send_file(web_dir / "index.html")
            return
        if decoded_path in ("/style.css", "/web/style.css"):
            self._send_file(web_dir / "style.css")
            return
        if decoded_path in ("/app.js", "/web/app.js"):
            self._send_file(web_dir / "app.js")
            return
        if decoded_path == "/头像.jpg":
            self._send_file(root_dir / "头像.jpg")
            return

        rel_font: str | None = None
        if decoded_path.startswith("/web/fonts/"):
            rel_font = decoded_path[len("/web/fonts/") :]
        elif decoded_path.startswith("/fonts/"):
            rel_font = decoded_path[len("/fonts/") :]

        if rel_font is not None:
            if not rel_font or rel_font.endswith("/"):
                self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "字体文件不存在")
                return
            fonts_root = (web_dir / "fonts").resolve()
            if not fonts_root.is_dir():
                self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "字体目录不存在")
                return
            target = (fonts_root / rel_font).resolve()
            if not target.is_relative_to(fonts_root):
                self._send_error_json(HTTPStatus.FORBIDDEN, "FORBIDDEN", "禁止访问字体目录之外的文件")
                return
            self._send_file(target)
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "请求的资源不存在")

    def _dispatch(self, method: str) -> None:
        self._body_consumed = False
        parsed_url = urlparse(self.path)
        decoded_path = self._check_path_security(parsed_url.path)
        if decoded_path is None:
            return

        if not decoded_path.startswith("/api/"):
            if method != "GET":
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "静态资源仅支持 GET 请求")
                return
            self._handle_static(decoded_path)
            return

        try:
            self._handle_api(method, decoded_path, parsed_url.query)
        except ValidationError as exc:
            self._send_error_json(exc.status, exc.code, exc.message)
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "INTERNAL_ERROR", f"服务器内部错误: {exc}")

    def _handle_api(self, method: str, path: str, query_str: str) -> None:
        if path == "/api/health":
            if method != "GET":
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 GET 方法")
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "status": "healthy",
                    "version": APP_VERSION,
                    "server_count": self.ctx.config_store.get_server_count(),
                },
            )
            return

        if path == "/api/servers":
            if method == "GET":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "servers": self.ctx.config_store.list_servers_public(),
                    },
                )
                return
            if method == "POST":
                body = self._read_json_body()
                fields = validate_create_server_payload(body)
                created = self.ctx.config_store.add_server(fields)
                self._send_json(
                    HTTPStatus.CREATED,
                    {
                        "ok": True,
                        "server": created,
                    },
                )
                return
            self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 GET 或 POST 方法")
            return

        if path == "/api/servers/test":
            if method != "POST":
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 POST 方法")
                return
            body = self._read_json_body()
            cfg = self._resolve_test_server_config(body)
            result = self.ctx.monitor_service.test_connection(cfg)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "result": result,
                },
            )
            return

        if path.startswith("/api/servers/"):
            server_id = path[len("/api/servers/") :]
            if not server_id or "/" in server_id:
                self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", "接口路径不存在")
                return

            if method == "PUT":
                body = self._read_json_body()
                patch = validate_update_server_payload(body)
                updated = self.ctx.config_store.update_server(server_id, patch)
                if updated is None:
                    self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"未找到服务器: {server_id}")
                    return
                self.ctx.monitor_service.invalidate_server(server_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "server": updated,
                    },
                )
                return

            if method == "DELETE":
                deleted = self.ctx.config_store.delete_server(server_id)
                if not deleted:
                    self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"未找到服务器: {server_id}")
                    return
                self.ctx.monitor_service.invalidate_server(server_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "deleted_id": server_id,
                    },
                )
                return

            self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 PUT 或 DELETE 方法")
            return

        if path == "/api/parse-ssh":
            if method != "POST":
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 POST 方法")
                return
            body = self._read_json_body()
            command = body.get("command")
            if not isinstance(command, str) or not command.strip():
                raise ValidationError("INVALID_SSH_COMMAND", "字段 command 不能为空且必须为字符串")
            try:
                parsed = parse_ssh_command(command)
            except ValueError as exc:
                raise ValidationError("INVALID_SSH_COMMAND", str(exc)) from exc
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "parsed": parsed,
                },
            )
            return

        if path == "/api/ssh-config/scan":
            if method != "GET":
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 GET 方法")
                return
            scan_result = parse_local_ssh_config()
            existing_keys = {
                (str(s["host"]).lower(), int(s["port"]), str(s["username"]))
                for s in self.ctx.config_store.list_servers_public()
            }
            annotated_hosts: list[dict[str, Any]] = []
            for item in scan_result["hosts"]:
                key = (str(item["host"]).lower(), int(item["port"]), str(item["username"]))
                entry = dict(item)
                entry["already_exists"] = key in existing_keys
                annotated_hosts.append(entry)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "path": scan_result["path"],
                    "exists": scan_result["exists"],
                    "hosts": annotated_hosts,
                },
            )
            return

        if path == "/api/ssh-config/import":
            if method != "POST":
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 POST 方法")
                return
            body = self._read_json_body()
            if body.get("all") is True:
                scan_result = parse_local_ssh_config()
                candidates = [h for h in scan_result["hosts"] if not h.get("is_git_host")]
            else:
                raw_hosts = body.get("hosts")
                if not isinstance(raw_hosts, list):
                    raise ValidationError("VALIDATION_ERROR", "字段 hosts 必须为服务器对象数组，或传入 all: true")
                candidates = raw_hosts

            imported, skipped = _import_ssh_hosts(self.ctx.config_store, candidates)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "imported_count": len(imported),
                    "skipped_count": skipped,
                    "imported": imported,
                    "servers": self.ctx.config_store.list_servers_public(),
                },
            )
            return

        if path == "/api/settings":
            if method == "GET":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "settings": self.ctx.config_store.get_settings(),
                    },
                )
                return
            if method == "PUT":
                body = self._read_json_body()
                patch = validate_settings_payload(body)
                updated = self.ctx.config_store.update_settings(patch)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "settings": updated,
                    },
                )
                return
            self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 GET 或 PUT 方法")
            return

        if path == "/api/status":
            if method != "GET":
                self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", "仅支持 GET 方法")
                return
            snapshot_gens_fn = getattr(self.ctx.monitor_service, "snapshot_generations", None)
            pre_gens = snapshot_gens_fn() if callable(snapshot_gens_fn) else None
            servers, settings = self.ctx.config_store.get_snapshot()
            params = parse_qs(query_str)
            filter_id = params.get("server_id", [None])[0]
            if filter_id:
                matched = [s for s in servers if s["id"] == filter_id]
                if not matched:
                    self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"未找到服务器: {filter_id}")
                    return
                target_servers = matched
            else:
                target_servers = servers

            raw_poll = self.ctx.monitor_service.poll_all(target_servers, settings)
            if target_servers:
                current_servers, _ = self.ctx.config_store.get_snapshot()
                current_ids = {s["id"] for s in current_servers}
                post_gens = snapshot_gens_fn() if callable(snapshot_gens_fn) else None
                for srv in target_servers:
                    sid = srv["id"]
                    deleted_concurrently = sid not in current_ids
                    gen_changed = False
                    if pre_gens is not None and post_gens is not None:
                        pre_global, pre_map = pre_gens
                        post_global, post_map = post_gens
                        gen_changed = (post_global != pre_global) or (
                            post_map.get(sid, 0) != pre_map.get(sid, 0)
                        )
                    if deleted_concurrently or gen_changed:
                        self.ctx.monitor_service.invalidate_server(sid)
            payload = build_status_response(raw_poll, settings)
            self._send_json(HTTPStatus.OK, payload)
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "NOT_FOUND", f"未知 API 路径: {path}")

    def _resolve_test_server_config(self, body: dict[str, Any]) -> dict[str, Any]:
        server_id = body.get("id")
        if server_id is not None:
            if not isinstance(server_id, str) or not server_id.strip():
                raise ValidationError("VALIDATION_ERROR", "字段 id 必须为非空字符串")
            stored = self.ctx.config_store.get_server_raw(server_id.strip())
            if stored is None:
                raise ValidationError("NOT_FOUND", f"未找到服务器: {server_id}", status=HTTPStatus.NOT_FOUND)
            patch = validate_update_server_payload(body)
            merged = dict(stored)
            for key in ("name", "group", "host", "port", "username", "auth_type", "key_path"):
                if key in patch:
                    merged[key] = patch[key]
            for secret_key in ("password", "key_passphrase"):
                if secret_key in patch:
                    val = patch[secret_key]
                    if isinstance(val, str) and val != "":
                        merged[secret_key] = val
            if merged["auth_type"] == "key" and not str(merged.get("key_path", "")).strip():
                raise ValidationError("VALIDATION_ERROR", "选择私钥认证时，私钥路径 key_path 不能为空")
            return merged

        inline_payload = dict(body)
        if not inline_payload.get("name"):
            inline_payload["name"] = str(inline_payload.get("host") or "test-server")
        return validate_create_server_payload(inline_payload)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:
        self._handle_unsupported_method("OPTIONS")

    def do_HEAD(self) -> None:
        self._handle_unsupported_method("HEAD")

    def do_PATCH(self) -> None:
        self._handle_unsupported_method("PATCH")

    def do_TRACE(self) -> None:
        self._handle_unsupported_method("TRACE")

    def do_CONNECT(self) -> None:
        self._handle_unsupported_method("CONNECT")

    def _handle_unsupported_method(self, method_name: str | None = None) -> None:
        self._body_consumed = False
        name = method_name or getattr(self, "command", None) or "UNKNOWN"
        self._send_error_json(HTTPStatus.METHOD_NOT_ALLOWED, "METHOD_NOT_ALLOWED", f"不支持的方法: {name}")

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        if int(code) == HTTPStatus.NOT_IMPLEMENTED:
            self._handle_unsupported_method()
            return
        super().send_error(code, message, explain)


def create_server(
    host: str | None = None,
    port: int | None = None,
    config_path: Path | str | None = None,
    monitor_service: MonitorService | None = None,
    root_dir: Path | str | None = None,
    web_dir: Path | str | None = None,
) -> GPUViewerHTTPServer:
    resolved_host = host if host is not None else os.environ.get("HOST", DEFAULT_HOST)
    resolved_port = DEFAULT_PORT if port is None else int(port)
    resolved_root = Path(root_dir or BASE_DIR).resolve()
    resolved_web = Path(web_dir or (resolved_root / "web")).resolve()
    resolved_config = Path(config_path or (resolved_root / "servers.json"))

    store = ConfigStore(resolved_config)
    monitor = monitor_service if monitor_service is not None else MonitorService()
    ctx = AppContext(
        config_store=store,
        monitor_service=monitor,
        root_dir=resolved_root,
        web_dir=resolved_web,
    )
    return GPUViewerHTTPServer((resolved_host, resolved_port), GPUViewerRequestHandler, ctx=ctx)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    env_host = os.environ.get("HOST", DEFAULT_HOST)
    env_port_raw = os.environ.get("PORT", str(DEFAULT_PORT))
    try:
        env_port = int(env_port_raw)
    except ValueError:
        print(f"错误: 环境变量 PORT={env_port_raw!r} 不是有效的整数端口。", file=sys.stderr)
        sys.exit(2)

    parser = argparse.ArgumentParser(description="GPU Viewer 本地 Web 监控服务")
    parser.add_argument("--host", default=env_host, help=f"监听地址（默认 {DEFAULT_HOST}）")
    parser.add_argument("--port", type=int, default=env_port, help=f"监听端口（默认 {DEFAULT_PORT}）")
    parser.add_argument("--config", default=None, help="servers.json 配置文件路径")
    args = parser.parse_args(argv)

    if not (1 <= args.port <= 65535):
        print(f"错误: 端口号必须在 1-65535 之间，当前为 {args.port}。", file=sys.stderr)
        sys.exit(2)
    return args


def _import_ssh_hosts(
    config_store: ConfigStore,
    candidates: list[Any],
) -> tuple[list[dict[str, Any]], int]:
    existing_keys = {
        (str(s["host"]).lower(), int(s["port"]), str(s["username"]))
        for s in config_store.list_servers_public()
    }
    imported: list[dict[str, Any]] = []
    skipped = 0
    for item in candidates:
        if not isinstance(item, dict):
            skipped += 1
            continue
        payload = {
            "name": str(item.get("name") or item.get("host") or "").strip(),
            "group": str(item.get("group") or "SSH Config").strip() or "SSH Config",
            "host": str(item.get("host") or "").strip(),
            "port": item.get("port", 22),
            "username": str(item.get("username") or "root").strip(),
            "auth_type": str(item.get("auth_type") or ("key" if item.get("key_path") else "password")).strip().lower(),
            "password": str(item.get("password") or ""),
            "key_path": str(item.get("key_path") or "").strip(),
            "key_passphrase": str(item.get("key_passphrase") or ""),
        }
        try:
            fields = validate_create_server_payload(payload)
        except ValidationError:
            skipped += 1
            continue
        dedup_key = (fields["host"].lower(), int(fields["port"]), fields["username"])
        if dedup_key in existing_keys:
            skipped += 1
            continue
        created = config_store.add_server(fields)
        existing_keys.add(dedup_key)
        imported.append(created)
    return imported, skipped


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    default_cfg_path = BASE_DIR / "servers.json"
    is_first_default_launch = (
        args.config is None
        and not default_cfg_path.exists()
        and os.environ.get("GPU_VIEWER_NO_AUTO_SSH_IMPORT") != "1"
    )
    try:
        server = create_server(host=args.host, port=args.port, config_path=args.config)
    except OSError as exc:
        print(
            f"错误: 无法绑定 {args.host}:{args.port}（端口可能已被占用）。请关闭已有实例或使用 --port <端口> 启动。\n详情: {exc}",
            file=sys.stderr,
        )
        sys.exit(1)

    if is_first_default_launch:
        try:
            scan = parse_local_ssh_config()
            auto_candidates = [h for h in scan["hosts"] if not h.get("is_git_host")]
            if auto_candidates:
                imported, _skipped = _import_ssh_hosts(server.ctx.config_store, auto_candidates)
                if imported:
                    print(
                        f"GPU Viewer 首次启动：已自动从 {scan['path']} 导入 {len(imported)} 台 SSH 服务器",
                        flush=True,
                    )
        except Exception:
            pass

    shutdown_event = threading.Event()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        if not shutdown_event.is_set():
            shutdown_event.set()
            threading.Thread(target=server.shutdown, daemon=True).start()

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass

    bound_host, bound_port = server.server_address[0], server.server_address[1]
    print(f"GPU Viewer 已启动: http://{bound_host}:{bound_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        server.server_close()
        server.ctx.monitor_service.close_all()


if __name__ == "__main__":
    main()
