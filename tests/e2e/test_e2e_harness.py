"""Always-run Stage 1 self-tests for the GPU Viewer E2E test harness.

These tests NEVER depend on `live_app` or `require_app` so they execute and pass
even before M1/M2 application artifacts are completed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.e2e.conftest import (
    WORKSPACE,
    enforce_app_readiness,
    generate_ed25519_keypair,
    generate_rsa_keypair,
    inspect_app_readiness,
)
from tests.e2e.mock_ssh_server import MockSSHServer
from tests.e2e.runtime_bridge import (
    CONDA_STRIP_VARS,
    build_clean_subprocess_env,
    resolve_edge_executable,
    resolve_paramiko_python,
)


def _run_paramiko_probe(code: str, payload: dict) -> dict:
    """Execute a Paramiko client probe snippet under `resolve_paramiko_python()`."""
    py_exe = resolve_paramiko_python()
    env = build_clean_subprocess_env()
    proc = subprocess.run(
        [py_exe, "-c", code],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Paramiko probe failed (rc={proc.returncode})\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return json.loads(proc.stdout.strip())


def test_harness_dual_python_discovery_and_clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Paramiko Python discovery, Edge discovery, and Conda env stripping."""
    py_exe = resolve_paramiko_python()
    assert Path(py_exe).is_file()

    edge_exe = resolve_edge_executable()
    assert Path(edge_exe).is_file()

    monkeypatch.setenv("CONDA_PREFIX", r"D:\FakeConda")
    monkeypatch.setenv("CONDA_DEFAULT_ENV", "base")
    monkeypatch.setenv("PYTHONHOME", r"D:\FakeHome")
    monkeypatch.setenv("PYTHONPATH", r"D:\FakePath")
    clean = build_clean_subprocess_env()
    for var in CONDA_STRIP_VARS:
        assert var not in clean
    assert clean["PYTHONUTF8"] == "1"
    assert clean["PYTHONIOENCODING"] == "utf-8"

    probe = _run_paramiko_probe(
        "import json, sys, paramiko; print(json.dumps({'ver': paramiko.__version__, 'exe': sys.executable}))",
        {},
    )
    assert probe["ver"]
    assert Path(probe["exe"]).is_file()


def test_harness_mock_ssh_password_and_concurrent_reuse() -> None:
    """Verify password auth, 6x concurrent exec reuse, and /stats telemetry."""
    with MockSSHServer({"mode": "busy"}) as srv:
        probe_code = """
import concurrent.futures, json, sys, paramiko
cfg = json.load(sys.stdin)
client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(cfg['host'], port=cfg['port'], username=cfg['user'], password=cfg['pw'], timeout=5)

def run_cmd(i):
    cmd = (
        "nvidia-smi --query-gpu=index,uuid,name,memory.used,memory.total,"
        "utilization.gpu,temperature.gpu,power.draw,power.limit --format=csv,noheader,nounits"
    )
    _, out, err = client.exec_command(cmd, timeout=5)
    rc = out.channel.recv_exit_status()
    return rc, out.read().decode().strip(), err.read().decode().strip()

with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
    results = list(pool.map(run_cmd, range(6)))
client.close()
print(json.dumps({'results': results}))
"""
        res = _run_paramiko_probe(
            probe_code,
            {"host": srv.host, "port": srv.ssh_port, "user": "root", "pw": "autodl123"},
        )
        assert len(res["results"]) == 6
        for rc, out, err in res["results"]:
            assert rc == 0, f"Unexpected rc={rc}, err={err}"
            assert "NVIDIA GeForce RTX 4090" in out
            assert "18432" in out

        stats = srv.stats()
        assert stats["connect_count"] == 1
        assert stats["auth_count"] == 1
        assert stats["exec_count"] == 6
        assert stats["poll_count"] == 6
        assert len(stats["last_commands"]) == 6


def test_harness_mock_ssh_rsa_and_ed25519_passphrase_keys(tmp_path: Path) -> None:
    """Verify RSA + Ed25519 encrypted key auth with passphrases."""
    rsa_priv, rsa_pub = generate_rsa_keypair(tmp_path, "id_rsa_enc", passphrase="rsa-secret")
    ed_priv, ed_pub = generate_ed25519_keypair(tmp_path, "id_ed_enc", passphrase="ed-secret")

    with MockSSHServer({"mode": "idle"}) as srv:
        srv.add_authorized_key(rsa_pub, username="root")
        srv.add_authorized_key(ed_pub, username="labuser")

        probe_code = """
import json, sys, paramiko
cfg = json.load(sys.stdin)
results = []
for item in cfg['cases']:
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    cls = paramiko.RSAKey if item['kind'] == 'rsa' else paramiko.Ed25519Key
    pkey = cls.from_private_key_file(item['key_path'], password=item['passphrase'])
    c.connect(cfg['host'], port=cfg['port'], username=item['user'], pkey=pkey, timeout=5, look_for_keys=False, allow_agent=False)
    _, out, _ = c.exec_command("nvidia-smi --query-gpu=index,utilization.gpu --format=csv,noheader,nounits", timeout=5)
    rc = out.channel.recv_exit_status()
    results.append({'rc': rc, 'out': out.read().decode().strip()})
    c.close()
print(json.dumps({'results': results}))
"""
        res = _run_paramiko_probe(
            probe_code,
            {
                "host": srv.host,
                "port": srv.ssh_port,
                "cases": [
                    {"kind": "rsa", "key_path": str(rsa_priv), "passphrase": "rsa-secret", "user": "root"},
                    {"kind": "ed25519", "key_path": str(ed_priv), "passphrase": "ed-secret", "user": "labuser"},
                ],
            },
        )
        assert res["results"][0]["rc"] == 0
        assert res["results"][1]["rc"] == 0
        assert "0, 2" in res["results"][0]["out"]


def test_harness_mock_ssh_scenarios_and_fault_modes() -> None:
    """Verify dynamic flip, nvidia_fail, auth_fail, hang_exec, hang_banner, vanished PID, [N/A], autodl-tmp."""
    with MockSSHServer(
        {
            "mode": "busy",
            "host_metrics": {
                "cpu_percent": 37.5,
                "memory_used_mb": 16384,
                "memory_total_mb": 65536,
                "disks": [
                    {"mount": "/", "free_gb": 40.0, "total_gb": 100.0},
                    {"mount": "/root/autodl-tmp", "free_gb": 120.0, "total_gb": 200.0},
                ],
            },
        }
    ) as srv:
        # 1. Dynamic busy -> idle flip + vanished PID + autodl-tmp + /proc/stat delta
        srv.set_scenario(
            vanished_pids=[9999],
            processes=[
                {
                    "gpu_uuid": "GPU-0001-BUSY",
                    "pid": 1001,
                    "user": "researcher_long_name_01",
                    "process_name": "python",
                    "used_memory_mb": 10240,
                    "command": 'python -c "a=[1,2]" --gpus 0,1',
                },
                {
                    "gpu_uuid": "GPU-0001-BUSY",
                    "pid": 9999,
                    "user": "ghost",
                    "process_name": "python",
                    "used_memory_mb": 512,
                    "command": "python ghost.py",
                },
            ],
        )

        probe_exec = """
import json, sys, paramiko
cfg = json.load(sys.stdin)
c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(cfg['host'], port=cfg['port'], username='root', password=cfg.get('pw', 'autodl123'), timeout=5)
outputs = {}
for name, cmd in cfg['cmds']:
    _, out, err = c.exec_command(cmd, timeout=5)
    rc = out.channel.recv_exit_status()
    outputs[name] = {'rc': rc, 'out': out.read().decode(), 'err': err.read().decode()}
c.close()
print(json.dumps(outputs))
"""
        out1 = _run_paramiko_probe(
            probe_exec,
            {
                "host": srv.host,
                "port": srv.ssh_port,
                "cmds": [
                    ("gpu", "nvidia-smi --query-gpu=index,utilization.gpu --format=csv,noheader,nounits"),
                    ("apps", "nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits"),
                    ("ps", "ps -eo pid=,user:32=,args="),
                    ("stat1", "head -n 1 /proc/stat"),
                    ("stat2", "head -n 1 /proc/stat"),
                    ("df", "df -B1 -P / /root/autodl-tmp"),
                ],
            },
        )
        assert "0, 94" in out1["gpu"]["out"]
        assert "9999" in out1["apps"]["out"]
        assert "9999" not in out1["ps"]["out"]
        assert "researcher_long_name_01" in out1["ps"]["out"]
        assert 'a=[1,2]' in out1["ps"]["out"]
        assert "/root/autodl-tmp" in out1["df"]["out"]
        assert out1["stat1"]["out"] != out1["stat2"]["out"]

        # 2. Flip to idle and [N/A] sensors
        srv.set_scenario(mode="idle")
        out_idle = _run_paramiko_probe(
            probe_exec,
            {
                "host": srv.host,
                "port": srv.ssh_port,
                "cmds": [("gpu", "nvidia-smi --query-gpu=index,utilization.gpu --format=csv,noheader,nounits")],
            },
        )
        assert "0, 2" in out_idle["gpu"]["out"]

        srv.set_scenario(mode="na_sensors")
        out_na = _run_paramiko_probe(
            probe_exec,
            {
                "host": srv.host,
                "port": srv.ssh_port,
                "cmds": [("gpu", "nvidia-smi --query-gpu=index,temperature.gpu,power.draw --format=csv,noheader,nounits")],
            },
        )
        assert "[Not Supported]" in out_na["gpu"]["out"]
        assert "[N/A]" in out_na["gpu"]["out"]

        # 3. nvidia_fail (direct + REMOTE_PROBE_COMMAND 2>&1 / $? expansion)
        srv.set_scenario(mode="nvidia_fail")
        out_fail = _run_paramiko_probe(
            probe_exec,
            {
                "host": srv.host,
                "port": srv.ssh_port,
                "cmds": [
                    ("gpu", "nvidia-smi --query-gpu=index --format=csv,noheader,nounits"),
                    (
                        "probe",
                        "\n".join(
                            [
                                'echo "===GPU==="',
                                "nvidia-smi --query-gpu=index --format=csv,noheader,nounits 2>&1",
                                'echo "===GPU_RC:$?==="',
                            ]
                        ),
                    ),
                ],
            },
        )
        assert out_fail["gpu"]["rc"] == 127
        assert "command not found" in out_fail["gpu"]["err"]
        assert out_fail["probe"]["rc"] == 0
        assert out_fail["probe"]["err"] == ""
        assert "command not found" in out_fail["probe"]["out"]
        assert "===GPU_RC:127===" in out_fail["probe"]["out"]

        # 4. auth_fail
        srv.set_scenario(mode="busy", auth_fail=True)
        out_auth = _run_paramiko_probe(
            """
import json, sys, paramiko
cfg = json.load(sys.stdin)
c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    c.connect(cfg['host'], port=cfg['port'], username='root', password='wrong', timeout=3)
    res = {'failed': False}
except paramiko.AuthenticationException as e:
    res = {'failed': True, 'type': type(e).__name__}
finally:
    c.close()
print(json.dumps(res))
""",
            {"host": srv.host, "port": srv.ssh_port},
        )
        assert out_auth["failed"] is True

        # 5. hang_exec
        srv.set_scenario(auth_fail=False, hang_exec=True, exec_delay_sec=2.5)
        out_hang_exec = _run_paramiko_probe(
            """
import json, sys, paramiko
cfg = json.load(sys.stdin)
c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(cfg['host'], port=cfg['port'], username='root', password='autodl123', timeout=3)
_, out, _ = c.exec_command("nvidia-smi", timeout=0.3)
try:
    out.read()
    res = {'timed_out': False}
except Exception as e:
    res = {'timed_out': True, 'type': type(e).__name__}
finally:
    c.close()
print(json.dumps(res))
""",
            {"host": srv.host, "port": srv.ssh_port},
        )
        assert out_hang_exec["timed_out"] is True

        # 6. hang_banner
        srv.set_scenario(hang_exec=False, exec_delay_sec=0.0, hang_banner=True, banner_delay_sec=2.5)
        out_hang_banner = _run_paramiko_probe(
            """
import json, sys, paramiko
cfg = json.load(sys.stdin)
c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
try:
    c.connect(cfg['host'], port=cfg['port'], username='root', password='autodl123', banner_timeout=0.3, timeout=0.5)
    res = {'timed_out': False}
except Exception as e:
    res = {'timed_out': True, 'type': type(e).__name__}
finally:
    c.close()
print(json.dumps(res))
""",
            {"host": srv.host, "port": srv.ssh_port},
        )
        assert out_hang_banner["timed_out"] is True


def test_harness_playwright_edge_and_alert_init_script(make_tracked_page) -> None:
    """Verify Playwright + headless Edge + ALERT_INIT_SCRIPT with 0 console errors."""
    html_doc = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <link rel="icon" href="data:,">
  <title>Harness Probe</title>
</head>
<body style="background:#FAF7F2; color:#2C2621;">
  <button id="fire-alert">Trigger Idle Alert</button>
  <script>
    document.getElementById('fire-alert').addEventListener('click', async () => {
      await Notification.requestPermission();
      new Notification('GPU Idle Alert', { body: 'GPU 0 is now idle!' });
      const ctx = new AudioContext();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = 660;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop();
    });
  </script>
</body>
</html>
""".encode("utf-8")

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_doc)))
            self.end_headers()
            self.wfile.write(html_doc)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        tp = make_tracked_page(viewport={"width": 1280, "height": 800})
        tp.page.goto(f"http://127.0.0.1:{port}/", wait_until="load")
        tp.page.click("#fire-alert")
        alerts = tp.page.evaluate("window.__e2eAlerts")
        assert alerts["permissionRequests"] == 1
        assert len(alerts["notifications"]) == 1
        assert alerts["notifications"][0]["title"] == "GPU Idle Alert"
        assert len(alerts["audioOscillators"]) == 1
        assert alerts["audioOscillators"][0]["started"] is True
        assert alerts["audioOscillators"][0]["stopped"] is True
        tp.assert_clean()
    finally:
        server.shutdown()
        server.server_close()


def test_harness_readiness_inspector_strict_vs_permissive(tmp_path: Path) -> None:
    """Verify inspect_app_readiness() detects missing vs complete artifact sets."""
    # Empty directory -> all required files reported missing
    missing_empty = inspect_app_readiness(tmp_path)
    assert "app.py" in missing_empty
    assert "web/index.html" in missing_empty
    assert "web/fonts/*.woff2" in missing_empty

    # Populate complete synthetic layout -> empty missing list
    for rel in (
        "app.py",
        "ssh_monitor.py",
        "API_CONTRACT.md",
        "servers.example.json",
        "requirements.txt",
        ".gitignore",
        "启动_Windows.bat",
        "启动_macOS.command",
        "web/index.html",
        "web/style.css",
        "web/app.js",
        "web/fonts/six-caps-latin.woff2",
    ):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("ok", encoding="utf-8")

    assert inspect_app_readiness(tmp_path) == []

    # Verify strict gate behavior via isolated subprocess pytest check when artifacts missing
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    empty_probe = tmp_path / "gate_test.py"
    empty_probe.write_text(
        "from pathlib import Path\n"
        "from tests.e2e.conftest import enforce_app_readiness\n"
        "def test_gate():\n"
        f"    enforce_app_readiness(Path(r'{tmp_path / 'empty_ws'}'))\n",
        encoding="utf-8",
    )
    env_permissive = os.environ.copy()
    env_permissive.pop("GPU_VIEWER_REQUIRE_APP", None)
    env_permissive["PYTHONPATH"] = str(WORKSPACE)
    r_skip = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(tmp_path / "pytest.ini"),
            f"--rootdir={tmp_path}",
            str(empty_probe),
            "-q",
        ],
        cwd=str(tmp_path),
        env=env_permissive,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_skip.returncode == 0, f"stdout={r_skip.stdout}\nstderr={r_skip.stderr}"
    assert "skipped" in r_skip.stdout.lower()

    env_strict = env_permissive.copy()
    env_strict["GPU_VIEWER_REQUIRE_APP"] = "1"
    r_fail = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-c",
            str(tmp_path / "pytest.ini"),
            f"--rootdir={tmp_path}",
            str(empty_probe),
            "-q",
        ],
        cwd=str(tmp_path),
        env=env_strict,
        capture_output=True,
        text=True,
        check=False,
    )
    assert r_fail.returncode != 0, f"stdout={r_fail.stdout}\nstderr={r_fail.stderr}"
    assert "failed" in r_fail.stdout.lower()
    assert "GPU_VIEWER_REQUIRE_APP=1" in r_fail.stdout
