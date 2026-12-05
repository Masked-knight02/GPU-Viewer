from __future__ import annotations

import csv
import errno
import io
import math
import os
import re
import shlex
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import paramiko

    _PARAMIKO_IMPORT_ERROR: Exception | None = None
except ImportError as exc:  # pragma: no cover - exercised when paramiko is absent
    paramiko = None  # type: ignore[assignment]
    _PARAMIKO_IMPORT_ERROR = exc


DEFAULT_SETTINGS: dict[str, int] = {
    "idle_vram_percent": 10,
    "idle_util_percent": 10,
    "high_temp_c": 80,
    "busy_threshold_percent": 80,
}

SSH_FLAGS_WITH_ARGS: set[str] = {
    "-b",
    "-c",
    "-D",
    "-E",
    "-e",
    "-F",
    "-I",
    "-i",
    "-J",
    "-L",
    "-l",
    "-m",
    "-O",
    "-o",
    "-p",
    "-Q",
    "-R",
    "-S",
    "-W",
    "-w",
}

NA_TOKENS: set[str] = {
    "",
    "[n/a]",
    "n/a",
    "[not supported]",
    "not supported",
    "err!",
    "[unknown error]",
    "unknown error",
}

REMOTE_PROBE_COMMAND = "\n".join(
    [
        'echo "===GPU==="',
        "nvidia-smi --query-gpu=index,uuid,name,memory.used,memory.total,utilization.gpu,temperature.gpu,power.draw,power.limit --format=csv,noheader,nounits 2>&1",
        'echo "===GPU_RC:$?==="',
        'echo "===PROC==="',
        "nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits 2>/dev/null || true",
        'echo "===PS==="',
        "ps -eo pid=,user:32=,args= 2>/dev/null || true",
        'echo "===STAT1==="',
        "head -n 1 /proc/stat 2>/dev/null || true",
        "sleep 0.15",
        'echo "===STAT2==="',
        "head -n 1 /proc/stat 2>/dev/null || true",
        'echo "===MEM==="',
        "cat /proc/meminfo 2>/dev/null || free -b 2>/dev/null || true",
        'echo "===DISK==="',
        "df -B1 -P / 2>/dev/null; [ -d /root/autodl-tmp ] && df -B1 -P /root/autodl-tmp 2>/dev/null || true",
        'echo "===END==="',
    ]
)

_SECTION_MARKER_RE = re.compile(r"^===([A-Z0-9_]+)(?::(-?\d+))?===$")
_BRACKETED_HOST_PORT_RE = re.compile(r"^\[([^\]]+)\](?::(.*))?$")
_LEADING_SSH_EXEC_RE = re.compile(
    r'^(?:"[^"]*?[\\/]ssh\.exe"|\'[^\']*?[\\/]ssh\.exe\'|[^\s"\']*?[\\/]ssh\.exe|ssh\.exe|ssh)(?=\s|$)',
    re.IGNORECASE,
)


def _require_paramiko() -> Any:
    if paramiko is not None:
        return paramiko
    mod = sys.modules.get("paramiko")
    if mod is not None:
        return mod
    detail = f" ({_PARAMIKO_IMPORT_ERROR})" if _PARAMIKO_IMPORT_ERROR else ""
    raise RuntimeError(
        f"缺少依赖 paramiko，无法建立 SSH 连接。请先运行 pip install -r requirements.txt{detail}"
    )


def _get_ssh_exceptions(pm: Any) -> tuple[type[BaseException], ...]:
    exc_types: list[type[BaseException]] = [EOFError, OSError, TimeoutError, socket.timeout]
    ssh_exc = getattr(pm, "SSHException", None)
    if isinstance(ssh_exc, type) and issubclass(ssh_exc, BaseException):
        exc_types.append(ssh_exc)
    exc_mod = getattr(pm, "ssh_exception", None)
    if exc_mod is not None:
        mod_ssh_exc = getattr(exc_mod, "SSHException", None)
        if isinstance(mod_ssh_exc, type) and issubclass(mod_ssh_exc, BaseException):
            exc_types.append(mod_ssh_exc)
    # Deduplicate preserving order
    seen: list[type[BaseException]] = []
    for t in exc_types:
        if t not in seen:
            seen.append(t)
    return tuple(seen)


def format_ssh_command(host: str, port: int, username: str) -> str:
    port_int = int(port)
    if port_int == 22:
        return f"ssh {username}@{host}"
    return f"ssh -p {port_int} {username}@{host}"


def _strip_leading_ssh_executable(cmd: str) -> tuple[str, bool]:
    m = _LEADING_SSH_EXEC_RE.match(cmd)
    if not m:
        return cmd, False
    return cmd[m.end() :].lstrip(), True


def parse_ssh_command(command: str) -> dict[str, Any]:
    if not isinstance(command, str):
        raise ValueError("SSH 命令必须为字符串")

    cleaned = re.sub(r"\\\r?\n", " ", command)
    cleaned = re.sub(r"[\r\n]+", " ", cleaned).strip()
    if not cleaned:
        raise ValueError("SSH 命令不能为空")

    # Handle case where entire command was pasted wrapped in matching outer quotes
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        try:
            outer_tokens = shlex.split(cleaned, posix=False)
        except ValueError:
            outer_tokens = []
        if len(outer_tokens) == 1:
            inner_candidate = cleaned[1:-1].strip()
            if any(ch.isspace() for ch in inner_candidate) or _LEADING_SSH_EXEC_RE.match(inner_candidate):
                cleaned = inner_candidate
                if not cleaned:
                    raise ValueError("SSH 命令不能为空")

    cleaned, stripped_exec = _strip_leading_ssh_executable(cleaned)
    if not cleaned:
        if stripped_exec:
            raise ValueError("SSH 命令缺少目标主机信息")
        raise ValueError("SSH 命令不能为空")

    try:
        tokens = shlex.split(cleaned, posix=True)
    except ValueError as exc:
        raise ValueError("SSH 命令格式无效（引号不匹配）") from exc

    if not tokens:
        raise ValueError("SSH 命令缺少目标主机信息")

    if not stripped_exec:
        first_base = os.path.basename(tokens[0].replace("\\", "/")).lower()
        if first_base in ("ssh", "ssh.exe"):
            tokens = tokens[1:]

    if not tokens:
        raise ValueError("SSH 命令缺少目标主机信息")

    explicit_port: int | None = None
    flag_user: str | None = None
    target: str | None = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            if i + 1 < len(tokens) and target is None:
                target = tokens[i + 1]
            break

        if tok == "-p":
            if i + 1 >= len(tokens):
                raise ValueError("SSH 命令中 -p 缺少端口号")
            explicit_port = _validate_port_str(tokens[i + 1])
            i += 2
            continue

        if tok.startswith("-p") and len(tok) > 2:
            explicit_port = _validate_port_str(tok[2:])
            i += 1
            continue

        if tok == "-l":
            if i + 1 >= len(tokens):
                raise ValueError("SSH 命令中 -l 缺少用户名")
            flag_user = tokens[i + 1].strip()
            if not flag_user:
                raise ValueError("SSH 命令中 -l 用户名不能为空")
            i += 2
            continue

        if tok.startswith("-l") and len(tok) > 2:
            flag_user = tok[2:].strip()
            if not flag_user:
                raise ValueError("SSH 命令中 -l 用户名不能为空")
            i += 1
            continue

        if tok in SSH_FLAGS_WITH_ARGS:
            if i + 1 >= len(tokens):
                raise ValueError(f"SSH 参数 {tok} 缺少参数值")
            i += 2
            continue

        if len(tok) > 2 and tok[:2] in SSH_FLAGS_WITH_ARGS:
            i += 1
            continue

        if tok.startswith("-") and len(tok) > 1:
            i += 1
            continue

        if target is None:
            target = tok
        i += 1

    if not target:
        raise ValueError("SSH 命令中未找到目标地址（user@host）")

    if "@" in target:
        username, host_part = target.split("@", 1)
    else:
        username = flag_user or ""
        host_part = target

    username = username.strip()
    host_part = host_part.strip()
    if not username or any(ch.isspace() for ch in username):
        raise ValueError("SSH 命令缺少有效的用户名（例如 root@host）")

    inline_port: int | None = None
    if host_part.startswith("["):
        m_bracket = _BRACKETED_HOST_PORT_RE.match(host_part)
        if not m_bracket:
            raise ValueError("SSH 命令中主机地址格式无效")
        host = m_bracket.group(1).strip()
        if m_bracket.group(2) is not None:
            inline_port = _validate_port_str(m_bracket.group(2))
    elif "[" in host_part or "]" in host_part:
        raise ValueError("SSH 命令中主机地址格式无效")
    elif host_part.count(":") == 1:
        host_raw, port_raw = host_part.split(":", 1)
        host = host_raw.strip()
        inline_port = _validate_port_str(port_raw)
    else:
        host = host_part

    if not host or any(ch.isspace() for ch in host):
        raise ValueError("SSH 命令缺少有效的主机地址")

    port = explicit_port if explicit_port is not None else (inline_port if inline_port is not None else 22)
    if not (1 <= port <= 65535):
        raise ValueError("SSH 端口必须在 1-65535 之间")

    return {
        "host": host,
        "port": port,
        "username": username,
        "ssh_command": format_ssh_command(host, port, username),
    }


def _validate_port_str(raw: str) -> int:
    if not isinstance(raw, str):
        raise ValueError(f"SSH 端口号无效: {raw!r}")
    port_str = raw.strip()
    if not (port_str.isascii() and port_str.isdigit()):
        raise ValueError(f"SSH 端口号无效: {raw!r}")
    port = int(port_str)
    if not (1 <= port <= 65535):
        raise ValueError(f"SSH 端口超出有效范围 (1-65535): {port}")
    return port


def _parse_optional_number(raw: str) -> float | None:
    cleaned = raw.strip()
    if cleaned.lower() in NA_TOKENS:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _normalize_number(value: float | None, decimals: int = 1) -> int | float | None:
    if value is None or not math.isfinite(value):
        return None
    rounded = round(value, decimals)
    if rounded.is_integer():
        return int(rounded)
    return rounded


def parse_nvidia_smi_gpus(csv_text: str) -> list[dict[str, Any]]:
    if not csv_text or not csv_text.strip():
        return []

    gpus: list[dict[str, Any]] = []
    reader = csv.reader(io.StringIO(csv_text), skipinitialspace=True)
    for row in reader:
        if len(row) < 9:
            continue
        try:
            index = int(row[0].strip())
        except ValueError:
            continue

        uuid = row[1].strip()
        name = row[2].strip()
        mem_used = _parse_optional_number(row[3])
        mem_total = _parse_optional_number(row[4])
        util = _parse_optional_number(row[5])
        temp = _parse_optional_number(row[6])
        power_draw = _parse_optional_number(row[7])
        power_limit = _parse_optional_number(row[8])

        if mem_used is not None and mem_total is not None and mem_total > 0:
            memory_percent: float | None = round(mem_used / mem_total * 100.0, 1)
        else:
            memory_percent = None

        gpus.append(
            {
                "index": index,
                "uuid": uuid,
                "name": name,
                "memory_used_mb": _normalize_number(mem_used, 1),
                "memory_total_mb": _normalize_number(mem_total, 1),
                "memory_percent": memory_percent,
                "utilization_gpu": _normalize_number(util, 1),
                "temperature_gpu": _normalize_number(temp, 1),
                "power_draw_w": _normalize_number(power_draw, 2),
                "power_limit_w": _normalize_number(power_limit, 2),
            }
        )

    return gpus


def parse_ps_output(ps_text: str) -> dict[int, dict[str, Any]]:
    if not ps_text or not ps_text.strip():
        return {}

    result: dict[int, dict[str, Any]] = {}
    for line in ps_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = stripped.split(None, 2)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        user = parts[1].strip() or "unknown"
        command = parts[2].strip() if len(parts) > 2 else ""
        result[pid] = {
            "pid": pid,
            "user": user,
            "command": command,
        }
    return result


def parse_nvidia_smi_processes(
    csv_text: str,
    ps_map: dict[int, dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    if not csv_text or not csv_text.strip():
        return {}

    grouped: dict[str, list[dict[str, Any]]] = {}
    reader = csv.reader(io.StringIO(csv_text), skipinitialspace=True)
    for row in reader:
        if len(row) < 3:
            continue
        gpu_uuid = row[0].strip()
        if not gpu_uuid:
            continue

        if len(row) >= 4:
            pid_raw = row[1].strip()
            proc_name = row[2].strip()
            mem_raw = row[3]
        else:
            pid_raw = row[1].strip()
            proc_name = ""
            mem_raw = row[2]

        try:
            pid = int(pid_raw)
        except ValueError:
            continue

        used_mb = _parse_optional_number(mem_raw)
        ps_entry = ps_map.get(pid)
        user = ps_entry["user"] if ps_entry and ps_entry.get("user") else "unknown"
        ps_cmd = ps_entry.get("command", "") if ps_entry else ""
        command = ps_cmd or proc_name or "(process exited)"

        grouped.setdefault(gpu_uuid, []).append(
            {
                "pid": pid,
                "user": user,
                "used_memory_mb": _normalize_number(used_mb, 1),
                "command": command,
            }
        )

    return grouped


def _extract_sections(raw_text: str) -> tuple[dict[str, str], dict[str, int]]:
    sections: dict[str, list[str]] = {}
    return_codes: dict[str, int] = {}
    current_name: str | None = None

    for line in raw_text.splitlines():
        m = _SECTION_MARKER_RE.match(line.strip())
        if m:
            marker = m.group(1)
            rc_str = m.group(2)
            if rc_str is not None and marker.endswith("_RC"):
                base_name = marker[:-3]
                try:
                    return_codes[base_name] = int(rc_str)
                except ValueError:
                    pass
                current_name = None
            elif marker == "END":
                current_name = None
            else:
                current_name = marker
                sections.setdefault(current_name, [])
            continue

        if current_name is not None:
            sections[current_name].append(line)

    return ({k: "\n".join(v) for k, v in sections.items()}, return_codes)


def _parse_cpu_stat_line(text: str) -> tuple[int, int] | None:
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^cpu\s+", stripped):
            parts = stripped.split()[1:]
            nums: list[int] = []
            for p in parts[:8]:
                try:
                    nums.append(int(p))
                except ValueError:
                    break
            if len(nums) >= 4:
                idle_all = nums[3] + (nums[4] if len(nums) >= 5 else 0)
                total = sum(nums)
                return total, idle_all
    return None


def _parse_all_cpu_stat_lines(text: str) -> list[tuple[int, int]]:
    samples: list[tuple[int, int]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^cpu\s+", stripped):
            parsed = _parse_cpu_stat_line(stripped)
            if parsed is not None:
                samples.append(parsed)
    return samples


def _parse_memory_info(mem_text: str) -> tuple[int | float | None, int | float | None, float | None]:
    if not mem_text or not mem_text.strip():
        return None, None, None

    meminfo: dict[str, int] = {}
    for line in mem_text.splitlines():
        m = re.match(r"^([A-Za-z0-9_()]+):\s*(\d+)\s*(?:kB)?", line.strip())
        if m:
            meminfo[m.group(1)] = int(m.group(2))

    if "MemTotal" in meminfo and meminfo["MemTotal"] > 0:
        total_kb = meminfo["MemTotal"]
        if "MemAvailable" in meminfo:
            avail_kb = meminfo["MemAvailable"]
        elif "MemFree" in meminfo:
            avail_kb = meminfo["MemFree"] + meminfo.get("Buffers", 0) + meminfo.get("Cached", 0)
        else:
            avail_kb = None

        if avail_kb is not None:
            avail_kb = max(0, min(total_kb, avail_kb))
            used_kb = total_kb - avail_kb
            total_mb = _normalize_number(total_kb / 1024.0, 1)
            used_mb = _normalize_number(used_kb / 1024.0, 1)
            mem_pct = round(used_kb / total_kb * 100.0, 1)
            return used_mb, total_mb, mem_pct

    # Fallback: `free -b`
    for line in mem_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Mem:"):
            parts = stripped.split()
            if len(parts) >= 3:
                try:
                    total_b = int(parts[1])
                    used_b = int(parts[2])
                    # If available column (col 6 in `free -b`) is present, compute used consistently if needed,
                    # or prefer `total - available` when available, else col 2 (`used`).
                    if len(parts) >= 7:
                        avail_b = int(parts[6])
                        used_b = max(0, total_b - avail_b)
                    if total_b > 0:
                        total_mb = _normalize_number(total_b / (1024.0 * 1024.0), 1)
                        used_mb = _normalize_number(used_b / (1024.0 * 1024.0), 1)
                        mem_pct = round(max(0.0, min(100.0, used_b / total_b * 100.0)), 1)
                        return used_mb, total_mb, mem_pct
                except ValueError:
                    pass

    return None, None, None


def _parse_disks(disk_text: str) -> list[dict[str, Any]]:
    if not disk_text or not disk_text.strip():
        return []

    disks: list[dict[str, Any]] = []
    seen_mounts: set[str] = set()
    seen_device_sizes: set[tuple[str, int]] = set()

    for line in disk_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith("filesystem"):
            continue
        parts = stripped.split(None, 5)
        if len(parts) < 6:
            continue
        device, total_s, used_s, avail_s, _cap_s, mount = parts
        try:
            total_b = int(total_s)
            used_b = int(used_s)
            avail_b = int(avail_s)
        except ValueError:
            continue

        mount = mount.strip()
        if not mount:
            continue
        if mount in seen_mounts or (device, total_b) in seen_device_sizes:
            continue

        seen_mounts.add(mount)
        seen_device_sizes.add((device, total_b))

        free_gb = round(avail_b / (1024.0 ** 3), 2)
        total_gb = round(total_b / (1024.0 ** 3), 2)
        used_percent = round(used_b / total_b * 100.0, 1) if total_b > 0 else 0.0

        disks.append(
            {
                "mount": mount,
                "free_gb": free_gb,
                "total_gb": total_gb,
                "used_percent": used_percent,
            }
        )

    return disks


def parse_host_metrics(raw_text: str) -> dict[str, Any]:
    if not raw_text or not raw_text.strip():
        return {
            "cpu_percent": None,
            "memory_used_mb": None,
            "memory_total_mb": None,
            "memory_percent": None,
            "disks": [],
        }

    sections, _ = _extract_sections(raw_text)
    if "STAT1" in sections or "STAT2" in sections or "MEM" in sections or "DISK" in sections:
        s1 = _parse_cpu_stat_line(sections.get("STAT1", ""))
        s2 = _parse_cpu_stat_line(sections.get("STAT2", ""))
        mem_text = sections.get("MEM", "")
        disk_text = sections.get("DISK", "")
    else:
        cpu_samples = _parse_all_cpu_stat_lines(raw_text)
        s1 = cpu_samples[0] if len(cpu_samples) >= 1 else None
        s2 = cpu_samples[1] if len(cpu_samples) >= 2 else None
        mem_text = raw_text
        disk_text = raw_text

    cpu_percent: float | None = None
    if s1 is not None and s2 is not None:
        total_diff = s2[0] - s1[0]
        idle_diff = s2[1] - s1[1]
        if total_diff > 0:
            cpu_percent = round(max(0.0, min(100.0, (total_diff - idle_diff) / total_diff * 100.0)), 1)
        elif total_diff == 0:
            cpu_percent = 0.0

    memory_used_mb, memory_total_mb, memory_percent = _parse_memory_info(mem_text)
    disks = _parse_disks(disk_text)

    return {
        "cpu_percent": cpu_percent,
        "memory_used_mb": memory_used_mb,
        "memory_total_mb": memory_total_mb,
        "memory_percent": memory_percent,
        "disks": disks,
    }


def classify_gpu_status(
    gpu: dict[str, Any],
    settings: dict[str, Any] | None = None,
) -> tuple[str, str]:
    merged = dict(DEFAULT_SETTINGS)
    if settings:
        for key in DEFAULT_SETTINGS:
            if key in settings and settings[key] is not None:
                merged[key] = settings[key]

    temp = gpu.get("temperature_gpu")
    mem_pct = gpu.get("memory_percent")
    util = gpu.get("utilization_gpu")

    if temp is not None and temp >= merged["high_temp_c"]:
        return ("hot", "🌡️ 温度偏高")

    if (
        mem_pct is not None
        and mem_pct < merged["idle_vram_percent"]
        and (util is None or util < merged["idle_util_percent"])
    ):
        return ("idle", "💤 空闲可抢")

    if (mem_pct is not None and mem_pct >= merged["busy_threshold_percent"]) or (
        util is not None and util >= merged["busy_threshold_percent"]
    ):
        return ("busy", "🔥 火力全开")

    return ("light", "⚡ 轻度使用")


def _load_private_key(key_path: str, passphrase: str | None) -> Any:
    pm = _require_paramiko()
    expanded = os.path.expanduser(key_path.strip())
    if not expanded or not os.path.isfile(expanded):
        raise FileNotFoundError(errno.ENOENT, "未找到私钥文件", expanded)

    key_classes = [
        cls
        for cls in (
            getattr(pm, "Ed25519Key", None),
            getattr(pm, "RSAKey", None),
            getattr(pm, "ECDSAKey", None),
            getattr(pm, "DSSKey", None),
        )
        if cls is not None
    ]
    if not key_classes:
        raise RuntimeError("当前 paramiko 版本未提供可用的私钥类型")

    exc_mod = getattr(pm, "ssh_exception", pm)
    pwd_req_exc = getattr(exc_mod, "PasswordRequiredException", None)
    ssh_exc_cls = getattr(exc_mod, "SSHException", Exception)

    password = passphrase if passphrase else None
    last_error: Exception | None = None
    for key_cls in key_classes:
        try:
            return key_cls.from_private_key_file(expanded, password=password)
        except Exception as exc:
            if pwd_req_exc is not None and isinstance(exc, pwd_req_exc):
                raise
            if isinstance(exc, (FileNotFoundError, IsADirectoryError, PermissionError)):
                raise
            last_error = exc
            continue

    if last_error is not None:
        if isinstance(last_error, ssh_exc_cls):
            raise last_error
        raise ssh_exc_cls(f"无法解析私钥文件 {expanded}: {last_error}") from last_error
    raise ssh_exc_cls(f"无法解析私钥文件: {expanded}")


def _format_ssh_error(exc: BaseException) -> str:
    if isinstance(exc, FileNotFoundError):
        return f"私钥文件不存在: {exc.filename or exc}"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "SSH 连接或命令执行超时"
    if isinstance(exc, RuntimeError):
        return str(exc)

    exc_name = type(exc).__name__
    msg = str(exc).strip()
    if exc_name == "PasswordRequiredException":
        return "私钥需要密码（passphrase），请在配置中填写私钥密码"
    if exc_name == "AuthenticationException":
        return "SSH 认证失败，请检查用户名、密码或私钥配置"
    if exc_name == "BadHostKeyException":
        return f"SSH 主机密钥校验失败: {msg}"
    if exc_name == "NoValidConnectionsError":
        return f"无法连接到服务器端口（连接被拒绝或网络不可达）"
    if exc_name == "SSHException":
        return f"SSH 协议错误: {msg or '连接异常'}"
    if isinstance(exc, OSError):
        return f"网络连接失败: {msg or exc_name}"
    return msg or exc_name


class MonitorService:
    def __init__(
        self,
        connect_timeout: float = 8.0,
        command_timeout: float = 12.0,
        max_workers: int = 8,
    ) -> None:
        self.connect_timeout = float(connect_timeout)
        self.command_timeout = float(command_timeout)
        self.max_workers = max(1, int(max_workers))

        self._pool_lock = threading.Lock()
        self._server_locks: dict[str, threading.Lock] = {}
        self._clients_lock = threading.Lock()
        self._clients: dict[str, Any] = {}
        self._server_fingerprints: dict[str, tuple[Any, ...]] = {}
        self._server_generations: dict[str, int] = {}
        self._global_generation: int = 0

    def _get_generation_locked(self, server_id: str) -> tuple[int, int]:
        return (self._global_generation, self._server_generations.get(server_id, 0))

    def snapshot_generations(self) -> tuple[int, dict[str, int]]:
        with self._clients_lock:
            return self._global_generation, dict(self._server_generations)

    def _get_server_lock(self, server_id: str) -> threading.Lock:
        with self._pool_lock:
            lock = self._server_locks.get(server_id)
            if lock is None:
                lock = threading.Lock()
                self._server_locks[server_id] = lock
            return lock

    @staticmethod
    def _server_fingerprint(server: dict[str, Any]) -> tuple[Any, ...]:
        return (
            server.get("host", ""),
            int(server.get("port") or 22),
            server.get("username", ""),
            server.get("auth_type", "password"),
            server.get("password", ""),
            server.get("key_path", ""),
            server.get("key_passphrase", ""),
        )

    def _build_client(self, server: dict[str, Any]) -> Any:
        pm = _require_paramiko()
        host = str(server.get("host", "")).strip()
        port = int(server.get("port") or 22)
        username = str(server.get("username", "")).strip()
        auth_type = str(server.get("auth_type", "password") or "password").strip().lower()

        connect_kwargs: dict[str, Any] = {
            "hostname": host,
            "port": port,
            "username": username,
            "timeout": self.connect_timeout,
            "banner_timeout": self.connect_timeout,
            "auth_timeout": self.connect_timeout,
            "look_for_keys": False,
            "allow_agent": False,
        }

        if auth_type == "key":
            key_path = str(server.get("key_path", "") or "").strip()
            key_passphrase = server.get("key_passphrase") or None
            connect_kwargs["pkey"] = _load_private_key(key_path, key_passphrase)
        else:
            connect_kwargs["password"] = server.get("password") or ""

        client = pm.SSHClient()
        try:
            client.set_missing_host_key_policy(pm.AutoAddPolicy())
            client.connect(**connect_kwargs)
        except Exception:
            try:
                client.close()
            except Exception:
                pass
            raise
        return client

    @staticmethod
    def _close_client_quietly(client: Any) -> None:
        if client is None:
            return
        try:
            client.close()
        except Exception:
            pass

    @staticmethod
    def _is_client_active(client: Any) -> bool:
        if client is None:
            return False
        try:
            transport = client.get_transport()
            return bool(transport is not None and transport.is_active())
        except Exception:
            return False

    def _exec_probe(self, client: Any) -> tuple[str, str, int]:
        _stdin, stdout, stderr = client.exec_command(REMOTE_PROBE_COMMAND, timeout=self.command_timeout)
        out_bytes = stdout.read()
        err_bytes = stderr.read()
        out_text = out_bytes.decode("utf-8", errors="replace") if isinstance(out_bytes, (bytes, bytearray)) else str(out_bytes)
        err_text = err_bytes.decode("utf-8", errors="replace") if isinstance(err_bytes, (bytes, bytearray)) else str(err_bytes)
        exit_code = 0
        channel = getattr(stdout, "channel", None)
        if channel is not None and hasattr(channel, "recv_exit_status"):
            try:
                exit_code = int(channel.recv_exit_status())
            except Exception:
                exit_code = 0
        return out_text, err_text, exit_code

    def _get_or_connect_client(self, server_id: str, server: dict[str, Any]) -> tuple[Any, bool, tuple[int, int]]:
        fp = self._server_fingerprint(server)
        stale_client = None
        with self._clients_lock:
            gen_before = self._get_generation_locked(server_id)
            cached = self._clients.get(server_id)
            cached_fp = self._server_fingerprints.get(server_id)
            if cached is not None:
                if cached_fp == fp and self._is_client_active(cached):
                    return cached, True, gen_before
                stale_client = self._clients.pop(server_id, None)
                self._server_fingerprints.pop(server_id, None)

        self._close_client_quietly(stale_client)
        new_client = self._build_client(server)
        invalidated = False
        with self._clients_lock:
            if self._get_generation_locked(server_id) != gen_before:
                invalidated = True
            else:
                self._clients[server_id] = new_client
                self._server_fingerprints[server_id] = fp
        if invalidated:
            self._close_client_quietly(new_client)
            raise RuntimeError("服务器配置已变更或已删除，连接已取消")
        return new_client, False, gen_before

    def _evict_client(self, server_id: str) -> None:
        with self._clients_lock:
            client = self._clients.pop(server_id, None)
            self._server_fingerprints.pop(server_id, None)
        self._close_client_quietly(client)

    def invalidate_server(self, server_id: str) -> None:
        if not server_id:
            return
        with self._clients_lock:
            self._server_generations[server_id] = self._server_generations.get(server_id, 0) + 1
            client = self._clients.pop(server_id, None)
            self._server_fingerprints.pop(server_id, None)
        self._close_client_quietly(client)

    def close_all(self) -> None:
        with self._clients_lock:
            self._global_generation += 1
            for sid in set(self._server_generations.keys()) | set(self._clients.keys()):
                self._server_generations[sid] = self._server_generations.get(sid, 0) + 1
            clients = list(self._clients.values())
            self._clients.clear()
            self._server_fingerprints.clear()
        for client in clients:
            self._close_client_quietly(client)

    @staticmethod
    def _base_server_record(server: dict[str, Any]) -> dict[str, Any]:
        host = str(server.get("host", "")).strip()
        port = int(server.get("port") or 22)
        username = str(server.get("username", "")).strip()
        return {
            "id": str(server.get("id", "")),
            "name": str(server.get("name", host)),
            "group": str(server.get("group", "默认分组") or "默认分组"),
            "host": host,
            "port": port,
            "username": username,
            "ssh_command": format_ssh_command(host, port, username),
        }

    def poll_server(
        self,
        server: dict[str, Any],
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        base = self._base_server_record(server)
        server_id = base["id"] or f"{base['username']}@{base['host']}:{base['port']}"
        merged_settings = dict(DEFAULT_SETTINGS)
        if settings:
            for k in DEFAULT_SETTINGS:
                if k in settings and settings[k] is not None:
                    merged_settings[k] = settings[k]

        lock = self._get_server_lock(server_id)
        start = time.perf_counter()

        try:
            with lock:
                client, reused, gen_before = self._get_or_connect_client(server_id, server)
                try:
                    out_text, err_text, _exit_code = self._exec_probe(client)
                except Exception as exc:
                    pm = _require_paramiko()
                    retry_excs = _get_ssh_exceptions(pm)
                    if reused and isinstance(exc, retry_excs):
                        self._evict_client(server_id)
                        with self._clients_lock:
                            current_gen = self._get_generation_locked(server_id)
                        if current_gen != gen_before:
                            raise RuntimeError("服务器配置已变更或已删除，连接已取消") from exc
                        client = self._build_client(server)
                        fp = self._server_fingerprint(server)
                        invalidated = False
                        with self._clients_lock:
                            if self._get_generation_locked(server_id) != gen_before:
                                invalidated = True
                            else:
                                self._clients[server_id] = client
                                self._server_fingerprints[server_id] = fp
                        if invalidated:
                            self._close_client_quietly(client)
                            raise RuntimeError("服务器配置已变更或已删除，连接已取消") from exc
                        try:
                            out_text, err_text, _exit_code = self._exec_probe(client)
                        except Exception as retry_exc:
                            if isinstance(retry_exc, retry_excs):
                                self._evict_client(server_id)
                            raise
                    else:
                        if isinstance(exc, retry_excs):
                            self._evict_client(server_id)
                        raise
        except Exception as exc:
            return {
                **base,
                "online": False,
                "latency_ms": None,
                "error": _format_ssh_error(exc),
                "idle_gpus": 0,
                "total_gpus": 0,
                "host_metrics": None,
                "gpus": [],
            }

        latency_ms = max(0, int(round((time.perf_counter() - start) * 1000)))
        sections, return_codes = _extract_sections(out_text)

        if sections:
            gpu_text = sections.get("GPU", "")
            proc_text = sections.get("PROC", "")
            ps_text = sections.get("PS", "")
        else:
            gpu_text = out_text
            proc_text = ""
            ps_text = ""

        gpus_raw = parse_nvidia_smi_gpus(gpu_text)
        ps_map = parse_ps_output(ps_text)
        proc_map = parse_nvidia_smi_processes(proc_text, ps_map)
        host_metrics = parse_host_metrics(out_text)

        gpus: list[dict[str, Any]] = []
        idle_count = 0
        for gpu in gpus_raw:
            status, status_label = classify_gpu_status(gpu, merged_settings)
            if status == "idle":
                idle_count += 1
            gpus.append(
                {
                    **gpu,
                    "status": status,
                    "status_label": status_label,
                    "processes": proc_map.get(gpu["uuid"], []),
                }
            )

        gpu_rc = return_codes.get("GPU", 0)
        gpu_error: str | None = None
        if not gpus and gpu_rc != 0:
            msg = gpu_text.strip() or err_text.strip()
            gpu_error = msg.splitlines()[0].strip() if msg else f"nvidia-smi 执行失败 (exit {gpu_rc})"
        elif not gpus and gpu_text.strip():
            lowered = gpu_text.lower()
            if "command not found" in lowered or "failed" in lowered or "error" in lowered:
                gpu_error = gpu_text.strip().splitlines()[0].strip()

        return {
            **base,
            "online": True,
            "latency_ms": latency_ms,
            "error": gpu_error,
            "idle_gpus": idle_count,
            "total_gpus": len(gpus),
            "host_metrics": host_metrics,
            "gpus": gpus,
        }

    def poll_all(
        self,
        servers: list[dict[str, Any]],
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        merged_settings = dict(DEFAULT_SETTINGS)
        if settings:
            for k, v in settings.items():
                if v is not None:
                    merged_settings[k] = v

        results: list[dict[str, Any]] = []
        if servers:
            workers = max(1, min(self.max_workers, len(servers)))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [executor.submit(self.poll_server, srv, merged_settings) for srv in servers]
                for srv, fut in zip(servers, futures):
                    try:
                        results.append(fut.result())
                    except Exception as exc:
                        base = self._base_server_record(srv)
                        results.append(
                            {
                                **base,
                                "online": False,
                                "latency_ms": None,
                                "error": _format_ssh_error(exc),
                                "idle_gpus": 0,
                                "total_gpus": 0,
                                "host_metrics": None,
                                "gpus": [],
                            }
                        )

        total_servers = len(results)
        online_servers = sum(1 for s in results if s.get("online"))
        offline_servers = total_servers - online_servers

        all_gpus = [g for s in results for g in (s.get("gpus") or [])]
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
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "settings": merged_settings,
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
            "servers": results,
        }

    def test_connection(self, server: dict[str, Any]) -> dict[str, Any]:
        start = time.perf_counter()
        client = None
        try:
            client = self._build_client(server)
            _stdin, stdout, stderr = client.exec_command(
                "nvidia-smi --query-gpu=index --format=csv,noheader,nounits",
                timeout=self.command_timeout,
            )
            out_bytes = stdout.read()
            err_bytes = stderr.read()
            out_text = out_bytes.decode("utf-8", errors="replace") if isinstance(out_bytes, (bytes, bytearray)) else str(out_bytes)
            err_text = err_bytes.decode("utf-8", errors="replace") if isinstance(err_bytes, (bytes, bytearray)) else str(err_bytes)

            exit_code = 0
            channel = getattr(stdout, "channel", None)
            if channel is not None and hasattr(channel, "recv_exit_status"):
                try:
                    exit_code = int(channel.recv_exit_status())
                except Exception:
                    exit_code = 0

            latency_ms = max(0, int(round((time.perf_counter() - start) * 1000)))
            gpu_indices = []
            for line in out_text.splitlines():
                val = line.strip()
                if val.isdigit():
                    gpu_indices.append(int(val))

            error_msg: str | None = None
            if exit_code != 0 and not gpu_indices:
                detail = (err_text or out_text).strip()
                error_msg = detail.splitlines()[0].strip() if detail else f"nvidia-smi 返回错误码 {exit_code}"

            return {
                "online": True,
                "latency_ms": latency_ms,
                "error": error_msg,
                "gpu_count": len(gpu_indices),
            }
        except Exception as exc:
            return {
                "online": False,
                "latency_ms": None,
                "error": _format_ssh_error(exc),
                "gpu_count": 0,
            }
        finally:
            self._close_client_quietly(client)


GIT_HOST_DOMAINS: set[str] = {
    "github.com",
    "ssh.github.com",
    "gitlab.com",
    "gitee.com",
    "bitbucket.org",
    "codeup.aliyun.com",
    "git.coding.net",
}


def _strip_ssh_quotes(value: str) -> str:
    val = value.strip()
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1].strip()
    return val


def _find_default_ssh_key() -> str:
    ssh_dir = Path.home() / ".ssh"
    for candidate in ("id_ed25519", "id_rsa", "id_ecdsa"):
        key_file = ssh_dir / candidate
        if key_file.is_file():
            return str(key_file)
    return ""


def parse_local_ssh_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Read and parse local OpenSSH config (~/.ssh/config) into GPU Viewer server candidates."""
    cfg_path = Path(config_path).expanduser() if config_path is not None else (Path.home() / ".ssh" / "config")
    if not cfg_path.is_file():
        return {
            "path": str(cfg_path),
            "exists": False,
            "hosts": [],
        }

    raw_text = ""
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            raw_text = cfg_path.read_text(encoding=encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raw_text = cfg_path.read_text(encoding="utf-8", errors="replace")

    blocks: list[tuple[list[str], dict[str, Any]]] = []
    current_aliases: list[str] | None = None
    current_opts: dict[str, Any] = {}
    in_match_block = False

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        # Split directive and value (supports "Key Value" or "Key=Value")
        m = re.match(r"^([A-Za-z0-9_-]+)(?:\s*=\s*|\s+)(.*)$", line)
        if not m:
            continue
        key = m.group(1).lower()
        val = m.group(2).strip()

        if key == "host":
            if current_aliases is not None:
                blocks.append((current_aliases, current_opts))
            in_match_block = False
            try:
                aliases = shlex.split(val)
            except ValueError:
                aliases = val.split()
            current_aliases = aliases
            current_opts = {}
            continue

        if key == "match":
            if current_aliases is not None:
                blocks.append((current_aliases, current_opts))
            current_aliases = None
            current_opts = {}
            in_match_block = True
            continue

        if in_match_block or current_aliases is None:
            continue

        # Strip inline trailing comments only if unquoted
        cleaned_val = _strip_ssh_quotes(val)
        if key == "identityfile":
            current_opts.setdefault("identityfile", []).append(cleaned_val)
        elif key not in current_opts:
            current_opts[key] = cleaned_val

    if current_aliases is not None:
        blocks.append((current_aliases, current_opts))

    # Extract global defaults from "Host *" blocks
    global_defaults: dict[str, Any] = {}
    for aliases, opts in blocks:
        if "*" in aliases:
            for k, v in opts.items():
                if k == "identityfile":
                    global_defaults.setdefault("identityfile", []).extend(v)
                elif k not in global_defaults:
                    global_defaults[k] = v

    default_key = _find_default_ssh_key()
    try:
        fallback_user = os.getlogin()
    except OSError:
        fallback_user = os.environ.get("USERNAME") or os.environ.get("USER") or "root"

    hosts: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for aliases, opts in blocks:
        for alias in aliases:
            if not alias or any(ch in alias for ch in ("*", "?", "!")):
                continue
            if alias in seen_names:
                continue

            hostname = str(opts.get("hostname") or "").strip()
            # Skip entries that don't define a concrete HostName and don't look like a host
            if not hostname:
                if "." in alias or ":" in alias:
                    hostname = alias
                else:
                    continue

            seen_names.add(alias)

            raw_port = opts.get("port") or global_defaults.get("port") or "22"
            try:
                port = int(str(raw_port).strip())
                if not (1 <= port <= 65535):
                    port = 22
            except (TypeError, ValueError):
                port = 22

            username = str(opts.get("user") or global_defaults.get("user") or fallback_user).strip() or "root"

            id_files: list[str] = list(opts.get("identityfile") or []) + list(global_defaults.get("identityfile") or [])
            chosen_key = ""
            for candidate in id_files:
                expanded = os.path.expanduser(candidate)
                if expanded:
                    chosen_key = expanded
                    if Path(expanded).is_file():
                        break

            if chosen_key:
                auth_type = "key"
                key_path = chosen_key
            elif default_key:
                auth_type = "key"
                key_path = default_key
            else:
                auth_type = "password"
                key_path = ""

            host_lower = hostname.lower()
            alias_lower = alias.lower()
            is_git_host = (
                host_lower in GIT_HOST_DOMAINS
                or any(host_lower.endswith("." + d) for d in GIT_HOST_DOMAINS)
                or alias_lower in GIT_HOST_DOMAINS
            )

            hosts.append(
                {
                    "name": alias,
                    "host": hostname,
                    "port": port,
                    "username": username,
                    "auth_type": auth_type,
                    "key_path": key_path,
                    "group": "SSH Config",
                    "is_git_host": is_git_host,
                }
            )

    return {
        "path": str(cfg_path),
        "exists": True,
        "hosts": hosts,
    }
