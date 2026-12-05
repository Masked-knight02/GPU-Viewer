"""Real localhost Paramiko 5.1.0 Mock SSH Server + Python control client.

IMPORTANT: `paramiko` is intentionally NOT imported at module top level so that
test runners without `paramiko` (e.g. Anaconda Python running pytest) can
import `MockSSHServer` and spawn this script under `resolve_paramiko_python()`.
"""

from __future__ import annotations

import argparse
import base64
import copy
import json
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Client wrapper (imported by pytest process; zero paramiko dependency)
# ---------------------------------------------------------------------------


class MockSSHServer:
    """Manages a subprocess Paramiko Mock SSH Server on 127.0.0.1."""

    def __init__(
        self,
        initial_scenario: dict[str, Any] | None = None,
        startup_timeout: float = 15.0,
    ) -> None:
        self._initial_scenario = initial_scenario or {}
        self._startup_timeout = startup_timeout
        self._proc: subprocess.Popen[str] | None = None
        self.host: str = "127.0.0.1"
        self.ssh_port: int = 0
        self.ctrl_port: int = 0

    def start(self) -> "MockSSHServer":
        if self._proc is not None:
            return self
        from tests.e2e.runtime_bridge import (
            build_clean_subprocess_env,
            resolve_paramiko_python,
        )

        py_exe = resolve_paramiko_python()
        script_path = Path(__file__).resolve()
        repo_root = script_path.parents[2]
        env = build_clean_subprocess_env()

        self._proc = subprocess.Popen(
            [py_exe, str(script_path), "--host", self.host],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            cwd=str(repo_root),
            env=env,
        )

        assert self._proc.stdout is not None
        ready_line = ""
        deadline = time.monotonic() + self._startup_timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                err = self._proc.stderr.read() if self._proc.stderr else ""
                raise RuntimeError(
                    f"MockSSHServer exited early (rc={self._proc.returncode}): {err}"
                )
            ready_line = self._proc.stdout.readline().strip()
            if ready_line:
                break
            time.sleep(0.02)

        if not ready_line:
            self.stop()
            raise TimeoutError("Timed out waiting for MockSSHServer ready handshake.")

        info = json.loads(ready_line)
        self.host = info["host"]
        self.ssh_port = int(info["ssh_port"])
        self.ctrl_port = int(info["ctrl_port"])

        if self._initial_scenario:
            self.set_scenario(**self._initial_scenario)
        return self

    def stop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream and not stream.closed:
                    stream.close()
            except OSError:
                pass

    def __enter__(self) -> "MockSSHServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _ctrl_request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if self.ctrl_port <= 0:
            raise RuntimeError("MockSSHServer is not started.")
        url = f"http://{self.host}:{self.ctrl_port}{path}"
        data = None
        headers: dict[str, str] = {}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"MockSSHServer control {method} {path} failed ({exc.code}): {body}"
            ) from exc

    def set_scenario(self, **kwargs: Any) -> dict[str, Any]:
        return self._ctrl_request("POST", "/scenario", kwargs)

    def add_authorized_key(
        self, public_key: str, username: str | None = None, replace: bool = False
    ) -> dict[str, Any]:
        return self._ctrl_request(
            "POST",
            "/auth/keys",
            {
                "keys": [{"public_key": public_key, "username": username}],
                "replace": replace,
            },
        )

    def clear_authorized_keys(self) -> dict[str, Any]:
        return self._ctrl_request("POST", "/auth/keys", {"clear": True})

    def drop_connections(self) -> dict[str, Any]:
        return self._ctrl_request("POST", "/drop_connections", {})

    def stats(self) -> dict[str, Any]:
        return self._ctrl_request("GET", "/stats")

    def reset(self, scenario: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._ctrl_request("POST", "/reset", scenario or {})


# ---------------------------------------------------------------------------
# Subprocess Paramiko Server implementation (runs under C:\Python314\python.exe)
# ---------------------------------------------------------------------------


DEFAULT_GPU_PRESETS: dict[str, dict[str, Any]] = {
    "busy": {
        "gpus": [
            {
                "index": 0,
                "uuid": "GPU-0001-BUSY",
                "name": "NVIDIA GeForce RTX 4090",
                "memory_used_mb": 18432,
                "memory_total_mb": 24576,
                "utilization_gpu": 94,
                "temperature_gpu": 72,
                "power_draw_w": 380.2,
                "power_limit_w": 450.0,
            }
        ],
        "processes": [
            {
                "gpu_uuid": "GPU-0001-BUSY",
                "pid": 1001,
                "user": "alice",
                "process_name": "python",
                "used_memory_mb": 18000,
                "command": "python train.py --epochs 100",
            }
        ],
    },
    "idle": {
        "gpus": [
            {
                "index": 0,
                "uuid": "GPU-0001-IDLE",
                "name": "NVIDIA GeForce RTX 4090",
                "memory_used_mb": 512,
                "memory_total_mb": 24576,
                "utilization_gpu": 2,
                "temperature_gpu": 36,
                "power_draw_w": 24.5,
                "power_limit_w": 450.0,
            }
        ],
        "processes": [],
    },
    "light": {
        "gpus": [
            {
                "index": 0,
                "uuid": "GPU-0001-LIGHT",
                "name": "NVIDIA GeForce RTX 4090",
                "memory_used_mb": 8192,
                "memory_total_mb": 24576,
                "utilization_gpu": 40,
                "temperature_gpu": 58,
                "power_draw_w": 160.0,
                "power_limit_w": 450.0,
            }
        ],
        "processes": [
            {
                "gpu_uuid": "GPU-0001-LIGHT",
                "pid": 1002,
                "user": "bob",
                "process_name": "python",
                "used_memory_mb": 8000,
                "command": "python eval.py --batch 32",
            }
        ],
    },
    "hot": {
        "gpus": [
            {
                "index": 0,
                "uuid": "GPU-0001-HOT",
                "name": "NVIDIA GeForce RTX 4090",
                "memory_used_mb": 12288,
                "memory_total_mb": 24576,
                "utilization_gpu": 65,
                "temperature_gpu": 86,
                "power_draw_w": 310.0,
                "power_limit_w": 450.0,
            }
        ],
        "processes": [
            {
                "gpu_uuid": "GPU-0001-HOT",
                "pid": 1003,
                "user": "carol",
                "process_name": "python",
                "used_memory_mb": 12000,
                "command": "python heavy_train.py --fp16",
            }
        ],
    },
    "zero_gpus": {
        "gpus": [],
        "processes": [],
    },
    "na_sensors": {
        "gpus": [
            {
                "index": 0,
                "uuid": "GPU-0001-NA",
                "name": "Tesla T4",
                "memory_used_mb": 0,
                "memory_total_mb": 15360,
                "utilization_gpu": "[N/A]",
                "temperature_gpu": "[Not Supported]",
                "power_draw_w": "[N/A]",
                "power_limit_w": "[Not Supported]",
            }
        ],
        "processes": [],
    },
}


def _default_state() -> dict[str, Any]:
    return {
        "mode": "busy",
        "username": "root",
        "password": "autodl123",
        "auth_fail": False,
        "hang_banner": False,
        "banner_delay_sec": 15.0,
        "drop_banner": False,
        "hang_exec": False,
        "exec_delay_sec": 0.0,
        "fail_open_session_once": False,
        "nvidia_exit_code": 0,
        "nvidia_error_msg": "",
        "gpus": None,
        "processes": None,
        "vanished_pids": [],
        "host_metrics": {
            "cpu_percent": 25.0,
            "memory_used_mb": 16384,
            "memory_total_mb": 65536,
            "disks": [
                {"mount": "/", "free_gb": 40.0, "total_gb": 100.0, "filesystem": "/dev/vda1"}
            ],
            "autodl_same_mount": False,
            "fail": False,
        },
        "sequence": [],
        "auto_flip_after_polls": None,
        "authorized_keys": [],
        "poll_count": 0,
        "connect_count": 0,
        "auth_count": 0,
        "exec_count": 0,
        "cpu_sample_idx": 0,
        "last_commands": [],
    }


def _split_shell_statements(cmd: str) -> list[str]:
    """Split a shell command by `;` and `\\n` outside single/double quotes."""
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    for ch in cmd:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            buf.append(ch)
            escaped = True
            continue
        if ch in ("'", '"'):
            if quote is None:
                quote = ch
            elif quote == ch:
                quote = None
            buf.append(ch)
            continue
        if quote is None and ch in (";", "\n"):
            stmt = "".join(buf).strip()
            if stmt:
                parts.append(stmt)
            buf.clear()
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _split_logical_ops(stmt: str) -> list[tuple[str | None, str]]:
    """Split a statement by `&&` and `||` outside quotes."""
    items: list[tuple[str | None, str]] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    pending_op: str | None = None
    while i < len(stmt):
        ch = stmt[i]
        if ch in ("'", '"'):
            if quote is None:
                quote = ch
            elif quote == ch:
                quote = None
            buf.append(ch)
            i += 1
            continue
        if quote is None and stmt[i : i + 2] in ("&&", "||"):
            items.append((pending_op, "".join(buf).strip()))
            pending_op = stmt[i : i + 2]
            buf.clear()
            i += 2
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        items.append((pending_op, tail))
    return items


def _expand_exit_status(raw: str, last_rc: int) -> str:
    """Expand `$?` to `str(last_rc)` outside single quotes (respecting backslash escapes)."""
    out: list[str] = []
    quote: str | None = None
    i = 0
    n = len(raw)
    rc_str = str(last_rc)
    while i < n:
        ch = raw[i]
        if ch == "\\" and quote != "'":
            if i + 1 < n:
                out.append(ch)
                out.append(raw[i + 1])
                i += 2
                continue
        if ch in ("'", '"'):
            if quote is None:
                quote = ch
            elif quote == ch:
                quote = None
            out.append(ch)
            i += 1
            continue
        if quote != "'" and ch == "$" and i + 1 < n and raw[i + 1] == "?":
            out.append(rc_str)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_redirections_and_strip(tokens: list[str]) -> tuple[list[str], bool, bool]:
    """Strip shell redirections/env prefixes and return (tokens, merge_err_to_out, suppress_err)."""
    cleaned: list[str] = []
    skip_next = False
    merge_err_to_out = False
    suppress_err = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        if tok == "2>&1":
            merge_err_to_out = True
            suppress_err = False
            continue
        if tok == "2>/dev/null":
            suppress_err = True
            merge_err_to_out = False
            continue
        if tok in (">/dev/null", "1>/dev/null"):
            continue
        if tok in (">", "2>", "1>", ">>"):
            if tok == "2>":
                suppress_err = True
            skip_next = True
            continue
        if tok.startswith("2>/"):
            suppress_err = True
            continue
        if tok.startswith(">/"):
            continue
        cleaned.append(tok)
    while cleaned and "=" in cleaned[0] and not cleaned[0].startswith("-"):
        key = cleaned[0].split("=", 1)[0]
        if key.replace("_", "").isalnum():
            cleaned.pop(0)
        else:
            break
    return cleaned, merge_err_to_out, suppress_err


def _strip_redirections_and_env(tokens: list[str]) -> list[str]:
    """Strip shell redirections (2>/dev/null, etc.) and leading VAR=val prefixes."""
    cleaned, _, _ = _parse_redirections_and_strip(tokens)
    return cleaned


class _ServerState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.data: dict[str, Any] = _default_state()
        self.active_transports: list[Any] = []
        self.stop_event = threading.Event()

    def apply_scenario_patch(self, patch: dict[str, Any]) -> None:
        transports_to_close: list[Any] = []
        with self.lock:
            for key, val in patch.items():
                if key == "host_metrics" and isinstance(val, dict):
                    merged = copy.deepcopy(self.data["host_metrics"])
                    merged.update(val)
                    self.data["host_metrics"] = merged
                else:
                    self.data[key] = copy.deepcopy(val)
            # If mode changed without explicit gpus/processes override in same patch,
            # clear stale overrides so preset takes effect cleanly.
            if "mode" in patch:
                if "gpus" not in patch:
                    self.data["gpus"] = None
                if "processes" not in patch:
                    self.data["processes"] = None
                if patch["mode"] == "nvidia_fail" and "nvidia_exit_code" not in patch:
                    self.data["nvidia_exit_code"] = 127
                    if "nvidia_error_msg" not in patch:
                        self.data["nvidia_error_msg"] = "bash: nvidia-smi: command not found\n"
                elif patch["mode"] == "driver_fail" and "nvidia_exit_code" not in patch:
                    self.data["nvidia_exit_code"] = 1
                    if "nvidia_error_msg" not in patch:
                        self.data["nvidia_error_msg"] = (
                            "NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver.\n"
                        )
                elif patch["mode"] in DEFAULT_GPU_PRESETS and "nvidia_exit_code" not in patch:
                    self.data["nvidia_exit_code"] = 0
                    self.data["nvidia_error_msg"] = ""
            if bool(patch.get("drop_banner")) or bool(patch.get("hang_banner")):
                transports_to_close = list(self.active_transports)
        for tr in transports_to_close:
            try:
                tr.close()
            except Exception:
                pass

    def active_snapshot(self, poll_idx: int) -> dict[str, Any]:
        snap = copy.deepcopy(self.data)
        seq = snap.get("sequence") or []
        if seq:
            idx = min(max(poll_idx, 0), len(seq) - 1)
            step = seq[idx]
            for k, v in step.items():
                if k == "host_metrics" and isinstance(v, dict):
                    snap["host_metrics"].update(v)
                else:
                    snap[k] = copy.deepcopy(v)
            if "mode" in step:
                if "gpus" not in step:
                    snap["gpus"] = None
                if "processes" not in step:
                    snap["processes"] = None
        flip = snap.get("auto_flip_after_polls")
        if isinstance(flip, dict) and (poll_idx + 1) >= int(flip.get("polls", 999999)):
            for k, v in flip.get("patch", {}).items():
                snap[k] = copy.deepcopy(v)
            if "mode" in flip.get("patch", {}):
                if "gpus" not in flip["patch"]:
                    snap["gpus"] = None
                if "processes" not in flip["patch"]:
                    snap["processes"] = None

        preset = DEFAULT_GPU_PRESETS.get(snap.get("mode", "busy"), DEFAULT_GPU_PRESETS["busy"])
        if snap.get("gpus") is None:
            snap["gpus"] = copy.deepcopy(preset["gpus"])
        if snap.get("processes") is None:
            snap["processes"] = copy.deepcopy(preset["processes"])
        return snap


def _format_gpu_field(gpu: dict[str, Any], field: str) -> str:
    mapping = {
        "index": "index",
        "uuid": "uuid",
        "gpu_uuid": "uuid",
        "name": "name",
        "gpu_name": "name",
        "memory.used": "memory_used_mb",
        "memory.total": "memory_total_mb",
        "utilization.gpu": "utilization_gpu",
        "temperature.gpu": "temperature_gpu",
        "power.draw": "power_draw_w",
        "power.limit": "power_limit_w",
    }
    key = mapping.get(field.strip(), field.strip())
    val = gpu.get(key, "[N/A]")
    if val is None:
        return "[N/A]"
    return str(val)


def _format_app_field(proc: dict[str, Any], field: str) -> str:
    mapping = {
        "gpu_uuid": "gpu_uuid",
        "pid": "pid",
        "process_name": "process_name",
        "used_memory": "used_memory_mb",
        "used_gpu_memory": "used_memory_mb",
    }
    key = mapping.get(field.strip(), field.strip())
    val = proc.get(key, "[N/A]")
    if val is None:
        return "[N/A]"
    return str(val)


def _run_shell_command(state: _ServerState, cmd_str: str) -> tuple[str, str, int]:
    with state.lock:
        state.data["last_commands"].append(cmd_str)
        if len(state.data["last_commands"]) > 100:
            state.data["last_commands"] = state.data["last_commands"][-100:]
        hang_exec = bool(state.data.get("hang_exec"))
        delay = float(state.data.get("exec_delay_sec") or 0.0)
        if hang_exec and delay <= 0:
            delay = 15.0

    if delay > 0:
        state.stop_event.wait(timeout=delay)

    # Check if command is wrapped in `bash -c "..."` or `sh -c "..."`
    stripped = cmd_str.strip()
    try:
        top_tokens = shlex.split(stripped)
        if (
            len(top_tokens) >= 3
            and top_tokens[0] in ("bash", "sh", "/bin/bash", "/bin/sh")
            and top_tokens[1] in ("-c", "-lc")
        ):
            stripped = top_tokens[2]
    except ValueError:
        pass

    # Normalize simple `if [ -d /root/autodl-tmp ]; then df -B1 -P /root/autodl-tmp; fi`
    # into `[ -d /root/autodl-tmp ] && df -B1 -P /root/autodl-tmp`
    if "if " in stripped and " then " in stripped and "fi" in stripped:
        stripped = (
            stripped.replace("if ", "")
            .replace("; then ", " && ")
            .replace(" then ", " && ")
            .replace("; fi", "")
            .replace(" fi", "")
        )

    out_chunks: list[str] = []
    err_chunks: list[str] = []
    last_rc = 0
    poll_snapshot: dict[str, Any] | None = None

    def get_snapshot() -> dict[str, Any]:
        nonlocal poll_snapshot
        if poll_snapshot is None:
            with state.lock:
                idx = state.data["poll_count"]
                poll_snapshot = state.active_snapshot(idx)
        return poll_snapshot

    for stmt in _split_shell_statements(stripped):
        for op, raw_sub in _split_logical_ops(stmt):
            if op == "&&" and last_rc != 0:
                continue
            if op == "||" and last_rc == 0:
                continue
            expanded_sub = _expand_exit_status(raw_sub, last_rc)
            sub_out, sub_err, sub_rc = _exec_single_pipeline(
                state, expanded_sub, get_snapshot
            )
            if sub_out:
                out_chunks.append(sub_out)
            if sub_err:
                err_chunks.append(sub_err)
            last_rc = sub_rc

    return "".join(out_chunks), "".join(err_chunks), last_rc


def _exec_single_pipeline(
    state: _ServerState,
    raw_sub: str,
    get_snapshot: Any,
) -> tuple[str, str, int]:
    # Support simple single-stage commands and basic `| head -n N` / `| grep ...`
    pipe_parts = [p.strip() for p in raw_sub.split("|")]
    out, err, rc = _exec_atom(state, pipe_parts[0], get_snapshot)
    for stage in pipe_parts[1:]:
        try:
            toks = _strip_redirections_and_env(shlex.split(stage))
        except ValueError:
            toks = stage.split()
        if not toks:
            continue
        if toks[0] == "head":
            n = 10
            if "-n" in toks:
                idx = toks.index("-n")
                if idx + 1 < len(toks):
                    n = int(toks[idx + 1])
            elif len(toks) > 1 and toks[1].startswith("-") and toks[1][1:].isdigit():
                n = int(toks[1][1:])
            lines = out.splitlines(keepends=True)
            out = "".join(lines[:n])
        elif toks[0] == "grep":
            pat = toks[-1].strip("^$")
            lines = [ln for ln in out.splitlines(keepends=True) if pat in ln]
            out = "".join(lines)
            rc = 0 if lines else 1
        elif toks[0] == "true":
            rc = 0
    return out, err, rc


def _exec_atom(
    state: _ServerState,
    raw_atom: str,
    get_snapshot: Any,
) -> tuple[str, str, int]:
    try:
        raw_tokens = shlex.split(raw_atom)
    except ValueError:
        raw_tokens = raw_atom.split()

    tokens, merge_err_to_out, suppress_err = _parse_redirections_and_strip(raw_tokens)
    out, err, rc = _exec_atom_tokens(state, tokens, get_snapshot)
    if merge_err_to_out:
        if err:
            out = out + err
            err = ""
    elif suppress_err:
        err = ""
    return out, err, rc


def _exec_atom_tokens(
    state: _ServerState,
    tokens: list[str],
    get_snapshot: Any,
) -> tuple[str, str, int]:
    if not tokens:
        return "", "", 0

    cmd = Path(tokens[0]).name

    if cmd == "true":
        return "", "", 0
    if cmd == "false":
        return "", "", 1

    if cmd == "echo":
        args = tokens[1:]
        no_nl = False
        if args and args[0] == "-n":
            no_nl = True
            args = args[1:]
        text = " ".join(args)
        return text + ("" if no_nl else "\n"), "", 0

    if cmd == "printf":
        if len(tokens) > 1:
            text = tokens[1].replace("\\n", "\n").replace("\\t", "\t")
            if len(tokens) > 2:
                try:
                    text = text % tuple(tokens[2:])
                except TypeError:
                    pass
            return text, "", 0
        return "", "", 0

    if cmd == "sleep":
        if len(tokens) > 1:
            try:
                sec = min(float(tokens[1]), 0.25)
                if sec > 0:
                    state.stop_event.wait(timeout=sec)
            except ValueError:
                pass
        return "", "", 0

    if cmd == "nproc":
        return "16\n", "", 0

    if cmd in ("test", "["):
        if "-d" in tokens:
            idx = tokens.index("-d")
            target = tokens[idx + 1] if idx + 1 < len(tokens) else ""
            snap = get_snapshot()
            hm = snap.get("host_metrics") or {}
            mounts = {d.get("mount") for d in hm.get("disks", [])}
            exists = target == "/" or target in mounts or (
                target == "/root/autodl-tmp" and bool(hm.get("autodl_same_mount"))
            )
            return "", "", (0 if exists else 1)
        return "", "", 0

    if cmd == "nvidia-smi":
        is_query_gpu = any(t.startswith("--query-gpu") for t in tokens)
        is_query_apps = any(t.startswith("--query-compute-apps") for t in tokens)

        if is_query_gpu:
            with state.lock:
                poll_idx = state.data["poll_count"]
                state.data["poll_count"] += 1
                snap = state.active_snapshot(poll_idx)
        else:
            snap = get_snapshot()

        exit_code = int(snap.get("nvidia_exit_code") or 0)
        mode = snap.get("mode", "busy")
        if mode == "nvidia_fail" and exit_code == 0:
            exit_code = 127
        if exit_code != 0:
            err_msg = snap.get("nvidia_error_msg") or "bash: nvidia-smi: command not found\n"
            return "", err_msg, exit_code

        if is_query_apps:
            fields = ["gpu_uuid", "pid", "process_name", "used_memory"]
            for t in tokens:
                if t.startswith("--query-compute-apps="):
                    fields = [f.strip() for f in t.split("=", 1)[1].split(",") if f.strip()]
            lines: list[str] = []
            for proc in snap.get("processes", []):
                row = ", ".join(_format_app_field(proc, f) for f in fields)
                lines.append(row + "\n")
            return "".join(lines), "", 0

        if is_query_gpu:
            fields = [
                "index",
                "uuid",
                "name",
                "memory.used",
                "memory.total",
                "utilization.gpu",
                "temperature.gpu",
                "power.draw",
                "power.limit",
            ]
            for t in tokens:
                if t.startswith("--query-gpu="):
                    fields = [f.strip() for f in t.split("=", 1)[1].split(",") if f.strip()]
            lines = []
            for gpu in snap.get("gpus", []):
                row = ", ".join(_format_gpu_field(gpu, f) for f in fields)
                lines.append(row + "\n")
            return "".join(lines), "", 0

        # Plain `nvidia-smi` invocation
        if not snap.get("gpus"):
            return "No devices were found\n", "", 0
        return "NVIDIA-SMI 550.54.14 Driver Version: 550.54.14 CUDA Version: 12.4\n", "", 0

    if cmd == "ps":
        snap = get_snapshot()
        vanished = {int(p) for p in snap.get("vanished_pids", [])}
        filter_pids: set[int] | None = None
        for i, tok in enumerate(tokens):
            if tok == "-p" and i + 1 < len(tokens):
                filter_pids = {
                    int(x.strip()) for x in tokens[i + 1].split(",") if x.strip().isdigit()
                }
            elif tok.startswith("-p") and len(tok) > 2:
                filter_pids = {
                    int(x.strip()) for x in tok[2:].split(",") if x.strip().isdigit()
                }
        lines = []
        for proc in snap.get("processes", []):
            pid = int(proc["pid"])
            if pid in vanished:
                continue
            if filter_pids is not None and pid not in filter_pids:
                continue
            user = proc.get("user", "root")
            command = proc.get("command", proc.get("process_name", "python"))
            lines.append(f"{pid:>7} {user:<32} {command}\n")
        return "".join(lines), "", 0

    if cmd in ("cat", "head"):
        snap = get_snapshot()
        hm = snap.get("host_metrics") or {}
        if hm.get("fail"):
            return "", "cat: read error\n", 1
        target = tokens[-1] if len(tokens) > 1 else ""
        if "/proc/stat" in target:
            cpu_pct = float(hm.get("cpu_percent", 25.0))
            with state.lock:
                sample = state.data["cpu_sample_idx"]
                state.data["cpu_sample_idx"] += 1
            total_ticks = 10000 + sample * 1000
            busy_base = 2000
            busy_delta = int(round(1000.0 * max(0.0, min(100.0, cpu_pct)) / 100.0))
            busy_ticks = busy_base + sample * busy_delta
            idle_ticks = total_ticks - busy_ticks
            user_ticks = int(busy_ticks * 0.8)
            sys_ticks = busy_ticks - user_ticks
            line = f"cpu  {user_ticks} 0 {sys_ticks} {idle_ticks} 0 0 0 0 0 0\n"
            if cmd == "head":
                return line, "", 0
            return line + f"cpu0 {user_ticks} 0 {sys_ticks} {idle_ticks} 0 0 0 0 0 0\n", "", 0

        if "/proc/meminfo" in target:
            total_mb = float(hm.get("memory_total_mb", 65536))
            used_mb = float(hm.get("memory_used_mb", 16384))
            total_kb = int(round(total_mb * 1024))
            avail_kb = max(0, int(round((total_mb - used_mb) * 1024)))
            free_kb = max(0, avail_kb - 1024)
            return (
                f"MemTotal:       {total_kb} kB\n"
                f"MemFree:        {free_kb} kB\n"
                f"MemAvailable:   {avail_kb} kB\n"
                f"Buffers:            1024 kB\n"
                f"Cached:                0 kB\n"
            ), "", 0

    if cmd == "free":
        snap = get_snapshot()
        hm = snap.get("host_metrics") or {}
        if hm.get("fail"):
            return "", "free: failed\n", 1
        total_mb = float(hm.get("memory_total_mb", 65536))
        used_mb = float(hm.get("memory_used_mb", 16384))
        avail_mb = max(0.0, total_mb - used_mb)
        mult = 1024
        if "-b" in tokens:
            mult = 1024 * 1024
        elif "-m" in tokens:
            mult = 1
        t = int(round(total_mb * mult))
        u = int(round(used_mb * mult))
        a = int(round(avail_mb * mult))
        return (
            "               total        used        free      shared  buff/cache   available\n"
            f"Mem:     {t:>11} {u:>11} {a:>11}           0           0 {a:>11}\n"
            "Swap:              0           0           0\n"
        ), "", 0

    if cmd == "df":
        snap = get_snapshot()
        hm = snap.get("host_metrics") or {}
        if hm.get("fail"):
            return "", "df: failed\n", 1
        unit_bytes = 1024
        unit_label = "1024-blocks"
        if "-B1" in tokens or "--block-size=1" in tokens:
            unit_bytes = 1
            unit_label = "1B-blocks"
        elif "-m" in tokens:
            unit_bytes = 1024 * 1024
            unit_label = "1M-blocks"

        requested_paths = [
            t for t in tokens[1:] if not t.startswith("-") and t.startswith("/")
        ]
        if not requested_paths:
            requested_paths = ["/"]

        disks = hm.get("disks") or [
            {"mount": "/", "free_gb": 40.0, "total_gb": 100.0, "filesystem": "/dev/vda1"}
        ]
        by_mount = {d["mount"]: d for d in disks}
        same_mount = bool(hm.get("autodl_same_mount"))

        lines = [f"Filesystem {unit_label} Used Available Capacity Mounted on\n"]
        errs: list[str] = []
        rc = 0
        seen_mounts: set[str] = set()
        for req_path in requested_paths:
            disk = by_mount.get(req_path)
            actual_mount = req_path
            if disk is None and req_path == "/root/autodl-tmp" and same_mount:
                disk = by_mount.get("/")
                actual_mount = "/"
            if disk is None:
                errs.append(f"df: {req_path}: No such file or directory\n")
                rc = 1
                continue
            if actual_mount in seen_mounts and req_path != actual_mount:
                # Real df prints the '/' row when asked for '/root/autodl-tmp' if on same fs
                pass
            seen_mounts.add(actual_mount)
            total_b = float(disk.get("total_gb", 100.0)) * (1024**3)
            free_b = float(disk.get("free_gb", 40.0)) * (1024**3)
            used_b = max(0.0, total_b - free_b)
            total_u = int(round(total_b / unit_bytes))
            used_u = int(round(used_b / unit_bytes))
            avail_u = int(round(free_b / unit_bytes))
            cap = int(round((used_b / total_b) * 100)) if total_b > 0 else 0
            fs = disk.get("filesystem", "/dev/vda1")
            lines.append(f"{fs} {total_u} {used_u} {avail_u} {cap}% {actual_mount}\n")
        if len(lines) == 1:
            return "", "".join(errs), rc
        return "".join(lines), "".join(errs), rc

    return "", "", 0


def _run_server_main(host: str) -> None:
    import paramiko  # Imported ONLY inside subprocess

    state = _ServerState()
    host_key = paramiko.RSAKey.generate(2048)

    def _parse_authorized_key(pubkey_str: str) -> tuple[str, bytes]:
        parts = pubkey_str.strip().split()
        if len(parts) < 2:
            raise ValueError(f"Invalid OpenSSH public key: {pubkey_str!r}")
        key_type = parts[0]
        blob = base64.b64decode(parts[1].encode("ascii"))
        return key_type, blob

    class _MockSSHInterface(paramiko.ServerInterface):
        def __init__(self) -> None:
            self.event = threading.Event()

        def check_channel_request(self, kind: str, chanid: int) -> int:
            if kind != "session":
                return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
            with state.lock:
                if state.data.get("fail_open_session_once"):
                    state.data["fail_open_session_once"] = False
                    return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
            return paramiko.OPEN_SUCCEEDED

        def get_allowed_auths(self, username: str) -> str:
            return "password,publickey"

        def check_auth_password(self, username: str, password: str) -> int:
            with state.lock:
                if state.data.get("auth_fail"):
                    return paramiko.AUTH_FAILED
                exp_user = state.data.get("username", "root")
                exp_pw = state.data.get("password", "autodl123")
                if username == exp_user and password == exp_pw:
                    state.data["auth_count"] += 1
                    return paramiko.AUTH_SUCCESSFUL
            return paramiko.AUTH_FAILED

        def check_auth_publickey(self, username: str, key: Any) -> int:
            with state.lock:
                if state.data.get("auth_fail"):
                    return paramiko.AUTH_FAILED
                key_name = key.get_name()
                key_blob = key.asbytes()
                for entry in state.data.get("authorized_keys", []):
                    req_user = entry.get("username")
                    if req_user and req_user != username:
                        continue
                    if entry["key_type"] == key_name and entry["blob"] == key_blob:
                        state.data["auth_count"] += 1
                        return paramiko.AUTH_SUCCESSFUL
            return paramiko.AUTH_FAILED

        def check_channel_exec_request(self, channel: Any, command: bytes) -> bool:
            cmd_str = command.decode("utf-8", errors="replace")
            with state.lock:
                state.data["exec_count"] += 1

            def _worker() -> None:
                # Mandatory Paramiko 5.1.0 invariant: yield 20ms so Paramiko sends
                # MSG_CHANNEL_SUCCESS before the worker writes and closes the channel.
                time.sleep(0.02)
                try:
                    out, err, rc = _run_shell_command(state, cmd_str)
                    if out:
                        channel.sendall(out.encode("utf-8"))
                    if err:
                        channel.sendall_stderr(err.encode("utf-8"))
                    channel.send_exit_status(rc)
                except Exception as exc:
                    try:
                        channel.sendall_stderr(f"MockSSH exec error: {exc}\n".encode("utf-8"))
                        channel.send_exit_status(1)
                    except Exception:
                        pass
                finally:
                    try:
                        channel.close()
                    except Exception:
                        pass

            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            return True

    def _handle_ssh_client(client_sock: socket.socket) -> None:
        with state.lock:
            drop_banner = bool(state.data.get("drop_banner"))
            hang_banner = bool(state.data.get("hang_banner"))
            banner_delay = float(state.data.get("banner_delay_sec") or 15.0)

        if drop_banner:
            try:
                client_sock.close()
            except OSError:
                pass
            return

        if hang_banner:
            state.stop_event.wait(timeout=banner_delay)
            try:
                client_sock.close()
            except OSError:
                pass
            return

        transport = None
        chans: list[Any] = []
        try:
            transport = paramiko.Transport(client_sock)
            transport.add_server_key(host_key)
            server = _MockSSHInterface()
            transport.start_server(server=server)
            with state.lock:
                if bool(state.data.get("drop_banner")) or bool(
                    state.data.get("hang_banner")
                ):
                    try:
                        transport.close()
                    except Exception:
                        pass
                    return
                state.data["connect_count"] += 1
                state.active_transports.append(transport)

            while transport.is_active() and not state.stop_event.is_set():
                chan = transport.accept(timeout=0.5)
                if chan is not None:
                    # Mandatory Paramiko 5.1.0 invariant: keep Channel references alive
                    # for the transport's lifetime so Channel.__del__ doesn't close them.
                    chans.append(chan)
        except Exception:
            pass
        finally:
            if transport is not None:
                with state.lock:
                    if transport in state.active_transports:
                        state.active_transports.remove(transport)
                try:
                    transport.close()
                except Exception:
                    pass
            try:
                client_sock.close()
            except OSError:
                pass

    ssh_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    ssh_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ssh_sock.bind((host, 0))
    ssh_sock.listen(64)
    ssh_sock.settimeout(0.5)
    ssh_port = int(ssh_sock.getsockname()[1])

    def _ssh_accept_loop() -> None:
        while not state.stop_event.is_set():
            try:
                client_sock, _ = ssh_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t = threading.Thread(
                target=_handle_ssh_client, args=(client_sock,), daemon=True
            )
            t.start()

    class _ControlHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            if self.path == "/stats":
                with state.lock:
                    active_cnt = sum(
                        1 for tr in state.active_transports if tr.is_active()
                    )
                    payload = {
                        "mode": state.data["mode"],
                        "auth_fail": state.data["auth_fail"],
                        "poll_count": state.data["poll_count"],
                        "connect_count": state.data["connect_count"],
                        "auth_count": state.data["auth_count"],
                        "exec_count": state.data["exec_count"],
                        "active_transports": active_cnt,
                        "last_commands": list(state.data["last_commands"]),
                    }
                self._send_json(200, payload)
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            body = self._read_json()
            if self.path == "/scenario":
                state.apply_scenario_patch(body)
                self._send_json(200, {"ok": True})
                return
            if self.path == "/auth/keys":
                with state.lock:
                    if body.get("clear"):
                        state.data["authorized_keys"] = []
                    else:
                        if body.get("replace"):
                            state.data["authorized_keys"] = []
                        for item in body.get("keys", []):
                            kt, blob = _parse_authorized_key(item["public_key"])
                            state.data["authorized_keys"].append(
                                {
                                    "key_type": kt,
                                    "blob": blob,
                                    "username": item.get("username"),
                                }
                            )
                self._send_json(200, {"ok": True})
                return
            if self.path == "/drop_connections":
                with state.lock:
                    transports = list(state.active_transports)
                closed = 0
                for tr in transports:
                    try:
                        tr.close()
                        closed += 1
                    except Exception:
                        pass
                self._send_json(200, {"ok": True, "closed": closed})
                return
            if self.path == "/reset":
                with state.lock:
                    auth_keys = list(state.data.get("authorized_keys", []))
                    state.data = _default_state()
                    state.data["authorized_keys"] = auth_keys
                if body:
                    state.apply_scenario_patch(body)
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"error": "not found"})

    ctrl_server = ThreadingHTTPServer((host, 0), _ControlHandler)
    ctrl_port = int(ctrl_server.server_address[1])

    ssh_thread = threading.Thread(target=_ssh_accept_loop, daemon=True)
    ssh_thread.start()
    ctrl_thread = threading.Thread(target=ctrl_server.serve_forever, daemon=True)
    ctrl_thread.start()

    def _shutdown(*_args: Any) -> None:
        state.stop_event.set()
        try:
            ssh_sock.close()
        except OSError:
            pass
        with state.lock:
            transports = list(state.active_transports)
        for tr in transports:
            try:
                tr.close()
            except Exception:
                pass
        try:
            ctrl_server.shutdown()
            ctrl_server.server_close()
        except Exception:
            pass

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # Emit ready JSON line to parent
    sys.stdout.write(
        json.dumps({"host": host, "ssh_port": ssh_port, "ctrl_port": ctrl_port}) + "\n"
    )
    sys.stdout.flush()

    # Wait until stdin closes (parent exits or calls stop())
    try:
        while not state.stop_event.is_set():
            chunk = sys.stdin.read(1)
            if chunk == "":
                break
    except Exception:
        pass
    finally:
        _shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mock Paramiko SSH Server")
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    _run_server_main(args.host)
