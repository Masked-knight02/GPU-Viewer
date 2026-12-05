"""Isolated subprocess runner for unmodified `app.py`."""

from __future__ import annotations

import json
import socket
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from tests.e2e.runtime_bridge import build_clean_subprocess_env, resolve_paramiko_python


# Chromium/Edge restricted unsafe ports >= 1024 (`net/base/port_util.cc` kRestrictedPorts / Fetch bad ports).
# Ports < 1024 are also rejected so ephemeral allocations never trigger `net::ERR_UNSAFE_PORT`.
CHROMIUM_RESTRICTED_PORTS: frozenset[int] = frozenset(
    {
        1719,  # h323gatestat
        1720,  # h323hostcall
        1723,  # pptp
        2049,  # nfs
        3659,  # apple-sasl
        4045,  # lockd
        4190,  # sieve
        5060,  # sip
        5061,  # sips
        6000,  # X11
        6566,  # sane-port
        6665,  # ircu
        6666,  # ircu
        6667,  # ircu
        6668,  # ircu
        6669,  # ircu
        6697,  # ircs-u
        10080,  # amanda
    }
)


def is_browser_safe_port(port: int) -> bool:
    """Return True if `port` is >= 1024 and not in Chromium's restricted port list."""
    return port >= 1024 and port not in CHROMIUM_RESTRICTED_PORTS


def allocate_free_port(host: str = "127.0.0.1", max_attempts: int = 64) -> int:
    """Bind an ephemeral TCP port on `host`, skipping <1024 and Chromium-restricted ports."""
    held_sockets: list[socket.socket] = []
    try:
        for _ in range(max_attempts):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind((host, 0))
                port = int(sock.getsockname()[1])
            except Exception:
                sock.close()
                raise
            if is_browser_safe_port(port):
                sock.close()
                return port
            held_sockets.append(sock)
    finally:
        for sock in held_sockets:
            try:
                sock.close()
            except OSError:
                pass
    raise RuntimeError(
        f"Failed to allocate a browser-safe ephemeral port on {host} after {max_attempts} attempts."
    )


def snapshot_file_state(path: Path) -> tuple[bool, int | None, int | None]:
    """Capture (exists, mtime_ns, size) for non-interference assertions."""
    if not path.exists():
        return (False, None, None)
    st = path.stat()
    return (True, st.st_mtime_ns, st.st_size)


@contextmanager
def guard_workspace_servers_json(workspace: Path) -> Iterator[None]:
    """Ensure `workspace/servers.json` is never created or modified during tests."""
    target = workspace / "servers.json"
    before = snapshot_file_state(target)
    try:
        yield
    finally:
        after = snapshot_file_state(target)
        assert after == before, (
            f"Workspace servers.json was modified during E2E test! "
            f"before={before}, after={after}"
        )


class AppRunner:
    """Launches unmodified `app.py` in an isolated subprocess with `--config`."""

    def __init__(
        self,
        workspace: Path,
        config_path: Path,
        host: str = "127.0.0.1",
        port: int | None = None,
        extra_env: dict[str, str] | None = None,
        startup_timeout: float = 10.0,
    ) -> None:
        self.workspace = Path(workspace)
        self.config_path = Path(config_path)
        self.host = host
        self.port = port
        self.extra_env = extra_env
        self.startup_timeout = startup_timeout
        self._proc: subprocess.Popen[str] | None = None
        self.stdout_text: str = ""
        self.stderr_text: str = ""

    @property
    def base_url(self) -> str:
        if self.port is None:
            raise RuntimeError("AppRunner has not allocated a port yet.")
        return f"http://{self.host}:{self.port}"

    def url(self, path: str = "/") -> str:
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    def start(self) -> "AppRunner":
        if self._proc is not None:
            return self
        app_py = self.workspace / "app.py"
        if not app_py.is_file():
            raise FileNotFoundError(f"Missing app.py at {app_py}")

        if self.port is None:
            self.port = allocate_free_port(self.host)

        py_exe = resolve_paramiko_python()
        env = build_clean_subprocess_env(self.extra_env)

        cmd = [
            py_exe,
            str(app_py),
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--config",
            str(self.config_path),
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(self.workspace),
            env=env,
        )

        health_url = self.url("/api/health")
        deadline = time.monotonic() + self.startup_timeout
        last_err: str = ""
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                out, err = self._proc.communicate(timeout=2)
                self.stdout_text = out
                self.stderr_text = err
                raise RuntimeError(
                    f"app.py exited prematurely (rc={self._proc.returncode}) "
                    f"on {self.base_url}\nSTDOUT:\n{out}\nSTDERR:\n{err}"
                )
            try:
                with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        if data.get("ok") is True:
                            return self
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
                last_err = str(exc)
            time.sleep(0.05)

        self.stop()
        raise TimeoutError(
            f"app.py failed to respond 200 on {health_url} within {self.startup_timeout}s "
            f"(last_err={last_err})\nSTDOUT:\n{self.stdout_text}\nSTDERR:\n{self.stderr_text}"
        )

    def stop(self) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    out, err = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, err = proc.communicate(timeout=3)
            else:
                out, err = proc.communicate(timeout=2)
            self.stdout_text = out or ""
            self.stderr_text = err or ""
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        finally:
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream and not stream.closed:
                        stream.close()
                except OSError:
                    pass

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def __enter__(self) -> "AppRunner":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()
