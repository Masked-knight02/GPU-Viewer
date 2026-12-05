"""Dual-Python runtime bridge and browser discovery for GPU Viewer E2E tests.

Allows pytest + Playwright (running under e.g. Anaconda Python 3.13) to spawn
the Paramiko Mock SSH Server and unmodified `app.py` using a Python interpreter
that has `paramiko` installed (e.g. `py -3.14` / `C:\\Python314\\python.exe`),
with Conda environment variables stripped and UTF-8 enabled.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

CONDA_STRIP_VARS = (
    "CONDA_PREFIX",
    "CONDA_DEFAULT_ENV",
    "CONDA_SHLVL",
    "CONDA_PROMPT_MODIFIER",
    "CONDA_EXE",
    "CONDA_PYTHON_EXE",
    "PYTHONHOME",
    "PYTHONPATH",
)

DEFAULT_EDGE_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def build_clean_subprocess_env(
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return a UTF-8 environment with Conda/Python isolation variables stripped."""
    env = os.environ.copy()
    for var in CONDA_STRIP_VARS:
        env.pop(var, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if extra_env:
        env.update(extra_env)
    return env


def _probe_paramiko_executable(cmd_prefix: list[str]) -> str | None:
    """Verify a Python launcher/executable has `paramiko` and return sys.executable."""
    try:
        proc = subprocess.run(
            [*cmd_prefix, "-c", "import sys, paramiko; print(sys.executable)"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=build_clean_subprocess_env(),
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    resolved = proc.stdout.strip().splitlines()
    if not resolved:
        return None
    exe_path = resolved[-1].strip()
    return exe_path if exe_path and Path(exe_path).exists() else None


def resolve_paramiko_python() -> str:
    """Locate a Python interpreter with `paramiko` available.

    Resolution order:
    1. `GPU_VIEWER_PYTHON` environment variable (validated)
    2. Current `sys.executable` if `paramiko` is importable
    3. `py -3.14` then `py -3` via Windows Python Launcher
    4. `C:\\Python314\\python.exe`, `python3`, `python` on PATH
    """
    candidates_checked: list[str] = []

    env_python = os.environ.get("GPU_VIEWER_PYTHON", "").strip()
    if env_python:
        resolved = _probe_paramiko_executable([env_python])
        if resolved:
            return resolved
        raise RuntimeError(
            f"GPU_VIEWER_PYTHON={env_python!r} is set but cannot import paramiko."
        )

    if importlib.util.find_spec("paramiko") is not None:
        return sys.executable
    candidates_checked.append(f"sys.executable({sys.executable})")

    if shutil.which("py"):
        for flag in ("-3.14", "-3"):
            resolved = _probe_paramiko_executable(["py", flag])
            if resolved:
                return resolved
            candidates_checked.append(f"py {flag}")

    known_paths: list[str] = [r"C:\Python314\python.exe"]
    for name in ("python3", "python"):
        found = shutil.which(name)
        if found:
            known_paths.append(found)

    seen: set[str] = set()
    for path in known_paths:
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen:
            continue
        seen.add(norm)
        if Path(path).exists():
            resolved = _probe_paramiko_executable([path])
            if resolved:
                return resolved
            candidates_checked.append(path)

    raise RuntimeError(
        "Unable to locate a Python interpreter with `paramiko` installed. "
        f"Checked: {', '.join(candidates_checked)}. "
        "Set GPU_VIEWER_PYTHON or install paramiko into Python 3.14."
    )


def resolve_edge_executable() -> str:
    """Locate the Microsoft Edge executable for Playwright headless checks."""
    env_edge = os.environ.get("GPU_VIEWER_EDGE_PATH", "").strip()
    if env_edge:
        if Path(env_edge).is_file():
            return env_edge
        raise FileNotFoundError(
            f"GPU_VIEWER_EDGE_PATH={env_edge!r} does not exist."
        )

    for candidate in DEFAULT_EDGE_PATHS:
        if Path(candidate).is_file():
            return candidate

    which_edge = shutil.which("msedge") or shutil.which("msedge.exe")
    if which_edge and Path(which_edge).is_file():
        return which_edge

    raise FileNotFoundError(
        "Microsoft Edge executable not found. Checked: "
        + ", ".join(DEFAULT_EDGE_PATHS)
        + ". Set GPU_VIEWER_EDGE_PATH to override."
    )
