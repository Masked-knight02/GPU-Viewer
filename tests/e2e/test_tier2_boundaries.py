"""Tier 2: 107 Boundary, Corner & Negative E2E Tests (E2E-T2-001 through E2E-T2-107)."""

from __future__ import annotations

import concurrent.futures
import fnmatch
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import pytest

from tests.e2e.app_runner import AppRunner, allocate_free_port
from tests.e2e.conftest import (
    ApiClient,
    TrackedPage,
    ui_click_server_card_button,
    ui_fill_and_save_server_modal,
    ui_fill_autodl_command,
    ui_goto_dashboard,
    ui_locate_server_card,
    ui_open_add_server_modal,
    ui_open_settings_modal,
    ui_update_settings_modal,
)
from tests.e2e.runtime_bridge import build_clean_subprocess_env, resolve_paramiko_python


# ---------------------------------------------------------------------------
# Feature #1: Local HTTP Server & Static Serving Boundaries (E2E-T2-001..006)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "paths",
    [
        pytest.param(["/../app.py", "/../ssh_monitor.py"], id="E2E-T2-001-dotdot-traversal"),
        pytest.param(["/%2e%2e/app.py", "/%2e%2e/servers.json"], id="E2E-T2-002-encoded-traversal"),
        pytest.param(["/fonts/../../servers.json", "/web/..%5capp.py"], id="E2E-T2-003-nested-backslash-traversal"),
    ],
)
def test_E2E_T2_001_003_path_traversal_blocked(
    api_client: ApiClient, paths: list[str]
) -> None:
    for path in paths:
        status, _, body = api_client.raw_request("GET", path)
        assert status in (403, 404), f"Expected 403/404 for {path}, got {status}"
        txt = body.decode("utf-8", errors="replace")
        assert "ThreadingHTTPServer" not in txt
        assert "MonitorService" not in txt


def test_E2E_T2_004_missing_static_files_return_404(api_client: ApiClient) -> None:
    for path in ("/does_not_exist.js", "/fonts/missing.woff2"):
        status, _, _ = api_client.raw_request("GET", path)
        assert status == 404


def test_E2E_T2_005_disallowed_methods_on_static_keep_server_alive(
    api_client: ApiClient,
) -> None:
    for method, path in (("POST", "/style.css"), ("DELETE", "/")):
        status, _, _ = api_client.raw_request(method, path)
        assert status in (404, 405)
    st, _, health = api_client.get("/api/health")
    assert st == 200 and health["ok"] is True


def test_E2E_T2_006_second_app_on_occupied_port_exits_nonzero(
    live_app: AppRunner, require_app: Path, tmp_path: Path
) -> None:
    py_exe = resolve_paramiko_python()
    proc = subprocess.run(
        [
            py_exe,
            str(require_app / "app.py"),
            "--host",
            "127.0.0.1",
            "--port",
            str(live_app.port),
            "--config",
            str(tmp_path / "conflict.json"),
        ],
        cwd=str(require_app),
        env=build_clean_subprocess_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=False,
    )
    assert proc.returncode != 0
    combined = (proc.stdout + proc.stderr).lower()
    assert combined.strip() != ""


# ---------------------------------------------------------------------------
# Feature #2: HTTP API Specification Boundaries (E2E-T2-007..012)
# ---------------------------------------------------------------------------


def test_E2E_T2_007_malformed_json_returns_400_envelope(api_client: ApiClient) -> None:
    st, _, data = api_client.post("/api/servers", raw_text='{"name": "bad')
    assert st == 400
    assert data["ok"] is False and "error" in data


def test_E2E_T2_008_parse_ssh_empty_or_non_object_400(api_client: ApiClient) -> None:
    for raw in ("", "[]"):
        st, _, data = api_client.post("/api/parse-ssh", raw_text=raw)
        assert st == 400 and data["ok"] is False


def test_E2E_T2_009_unknown_server_id_returns_404(api_client: ApiClient) -> None:
    st_put, _, d_put = api_client.put("/api/servers/no-such-id", {"name": "x"})
    st_del, _, d_del = api_client.delete("/api/servers/no-such-id")
    assert st_put == 404 and d_put["ok"] is False
    assert st_del == 404 and d_del["ok"] is False


def test_E2E_T2_010_unknown_api_endpoint_404(api_client: ApiClient) -> None:
    st, _, data = api_client.get("/api/nonexistent")
    assert st == 404 and data["ok"] is False


def test_E2E_T2_011_method_not_allowed_405(api_client: ApiClient) -> None:
    for method, path in (
        ("PATCH", "/api/servers"),
        ("POST", "/api/health"),
        ("DELETE", "/api/status"),
    ):
        st, _, data = api_client.json_request(method, path)
        assert st == 405 and data["ok"] is False


def test_E2E_T2_012_test_connection_closed_port_returns_200_offline(
    api_client: ApiClient,
) -> None:
    st, _, data = api_client.post(
        "/api/servers/test",
        {
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
            "auth_type": "password",
            "password": "x",
        },
    )
    assert st == 200 and data["ok"] is True
    assert data["result"]["online"] is False
    assert data["result"]["error"]


# ---------------------------------------------------------------------------
# Feature #3: Multi-Auth SSH Client Boundaries (E2E-T2-013..017)
# ---------------------------------------------------------------------------


def test_E2E_T2_013_wrong_password_friendly_error(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle", password="right")
    api_client.add_mock_server(ssh, password="wrong")
    _, _, data = api_client.get("/api/status")
    srv = data["servers"][0]
    assert srv["online"] is False and srv["error"]


def test_E2E_T2_014_wrong_key_passphrase_error(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any], tmp_path: Path
) -> None:
    from tests.e2e.conftest import generate_rsa_keypair

    priv, pub = generate_rsa_keypair(tmp_path, "id_rsa_pw", passphrase="real-pw")
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="root")
    api_client.add_mock_server(
        ssh, auth_type="key", password="", key_path=str(priv), key_passphrase="wrong-pw"
    )
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["online"] is False
    assert data["servers"][0]["error"]


def test_E2E_T2_015_encrypted_key_missing_passphrase_error(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any], tmp_path: Path
) -> None:
    from tests.e2e.conftest import generate_ed25519_keypair

    priv, pub = generate_ed25519_keypair(tmp_path, "id_ed_pw", passphrase="secret")
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="root")
    api_client.add_mock_server(
        ssh, auth_type="key", password="", key_path=str(priv), key_passphrase=""
    )
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["online"] is False
    assert data["servers"][0]["error"]


def test_E2E_T2_016_nonexistent_key_path_error(api_client: ApiClient) -> None:
    api_client.post(
        "/api/servers",
        {
            "name": "MissingKey",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "key",
            "key_path": "/no/such/key_file_12345",
        },
    )
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["online"] is False
    assert data["servers"][0]["error"]


def test_E2E_T2_017_unsupported_auth_type_400(api_client: ApiClient) -> None:
    st, _, data = api_client.post(
        "/api/servers",
        {
            "name": "BadAuthType",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "kerberos",
        },
    )
    assert st == 400 and data["ok"] is False


# ---------------------------------------------------------------------------
# Feature #4: Connection Pooling & Reuse Boundaries (E2E-T2-018..022)
# ---------------------------------------------------------------------------


def test_E2E_T2_018_pool_recovers_after_dropped_tcp_socket(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh)
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["online"] is True

    ssh.drop_connections()
    time.sleep(0.1)
    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["online"] is True
    assert ssh.stats()["auth_count"] >= 2


def test_E2E_T2_019_pool_recovers_on_open_session_failure(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh)
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["online"] is True

    ssh.set_scenario(fail_open_session_once=True)
    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["online"] is True


def test_E2E_T2_020_put_invalidates_old_credentials(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle", password="pw1")
    srv = api_client.add_mock_server(ssh, password="pw1")
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["online"] is True

    ssh.set_scenario(password="pw2")
    api_client.put(f"/api/servers/{srv['id']}", {"password": "wrong-new-pw"})
    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["online"] is False


def test_E2E_T2_021_concurrent_delete_and_status_no_500(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy", exec_delay_sec=0.15)
    srv = api_client.add_mock_server(ssh)

    def _poll() -> int:
        st, _, _ = ApiClient(api_client.base_url).get("/api/status")
        return st

    def _delete() -> int:
        time.sleep(0.05)
        st, _, _ = ApiClient(api_client.base_url).delete(f"/api/servers/{srv['id']}")
        return st

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        f1 = pool.submit(_poll)
        f2 = pool.submit(_delete)
        f3 = pool.submit(_poll)
        results = [f1.result(), f2.result(), f3.result()]
    assert all(code in (200, 404) for code in results)


def test_E2E_T2_022_offline_then_recovers_and_pools(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle", drop_banner=True)
    api_client.add_mock_server(ssh)
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["online"] is False

    ssh.set_scenario(drop_banner=False)
    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["online"] is True
    auth_after_2 = ssh.stats()["auth_count"]

    _, _, d3 = api_client.get("/api/status")
    assert d3["servers"][0]["online"] is True
    assert ssh.stats()["auth_count"] == auth_after_2


# ---------------------------------------------------------------------------
# Feature #5: Parallel Collection & Error Isolation Boundaries (E2E-T2-023..027)
# ---------------------------------------------------------------------------


def test_E2E_T2_023_hanging_server_isolated_from_fast_server(
    live_app: AppRunner, make_mock_ssh: Callable[..., Any]
) -> None:
    api = ApiClient(live_app.base_url, timeout=30.0)
    s_fast = make_mock_ssh(mode="idle", exec_delay_sec=0.05)
    s_hang = make_mock_ssh(mode="busy", hang_exec=True, exec_delay_sec=25.0)
    api.add_mock_server(s_fast, name="FastNode")
    api.add_mock_server(s_hang, name="HangNode")
    _, _, data = api.get("/api/status")
    by_name = {s["name"]: s for s in data["servers"]}
    assert by_name["FastNode"]["online"] is True
    assert by_name["HangNode"]["online"] is False
    assert by_name["HangNode"]["error"]


def test_E2E_T2_024_all_servers_offline_mood(api_client: ApiClient) -> None:
    for i in range(3):
        api_client.post(
            "/api/servers",
            {
                "name": f"Dead-{i}",
                "host": "127.0.0.1",
                "port": allocate_free_port("127.0.0.1"),
                "username": "root",
                "auth_type": "password",
                "password": "x",
            },
        )
    st, _, data = api_client.get("/api/status")
    assert st == 200
    assert data["summary"]["online_servers"] == 0
    assert data["summary"]["offline_servers"] == 3
    assert data["summary"]["cluster_mood"] == "all_offline"


def test_E2E_T2_025_zero_servers_configured(api_client: ApiClient) -> None:
    st, _, data = api_client.get("/api/status")
    assert st == 200
    assert data["servers"] == []
    assert data["summary"]["total_servers"] == 0
    assert data["summary"]["total_gpus"] == 0


def test_E2E_T2_026_unresolvable_host_isolated(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="HealthyPeer")
    api_client.post(
        "/api/servers",
        {
            "name": "BadDNS",
            "host": "nonexistent.invalid.local",
            "port": 22,
            "username": "root",
            "auth_type": "password",
            "password": "x",
        },
    )
    _, _, data = api_client.get("/api/status")
    by_name = {s["name"]: s for s in data["servers"]}
    assert by_name["HealthyPeer"]["online"] is True
    assert by_name["BadDNS"]["online"] is False
    assert by_name["BadDNS"]["error"]


def test_E2E_T2_027_broken_ssh_banner_eof_isolated(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    s_ok = make_mock_ssh(mode="idle")
    s_eof = make_mock_ssh(mode="busy", drop_banner=True)
    api_client.add_mock_server(s_ok, name="BannerOK")
    api_client.add_mock_server(s_eof, name="BannerEOF")
    _, _, data = api_client.get("/api/status")
    by_name = {s["name"]: s for s in data["servers"]}
    assert by_name["BannerOK"]["online"] is True
    assert by_name["BannerEOF"]["online"] is False


# ---------------------------------------------------------------------------
# Feature #6: Per-GPU nvidia-smi Parsing Boundaries (E2E-T2-028..032)
# ---------------------------------------------------------------------------


def test_E2E_T2_028_na_sensors_null_and_ui_na(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="na_sensors")
    api_client.add_mock_server(ssh, name="NASensorNode")
    _, _, data = api_client.get("/api/status")
    g = data["servers"][0]["gpus"][0]
    assert g["utilization_gpu"] is None
    assert g["temperature_gpu"] is None
    assert g["power_draw_w"] is None
    assert g["power_limit_w"] is None

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body = tracked_page.page.locator("body").inner_text()
    assert "N/A" in body
    assert "NaN" not in body
    tracked_page.assert_clean()


def test_E2E_T2_029_zero_gpus_exit_0(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="zero_gpus")
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    srv = data["servers"][0]
    assert srv["online"] is True
    assert srv["gpus"] == []
    assert srv["total_gpus"] == 0
    assert srv["idle_gpus"] == 0


def test_E2E_T2_030_nvidia_smi_command_not_found(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="nvidia_fail")
    api_client.add_mock_server(ssh)
    st, _, data = api_client.get("/api/status")
    assert st == 200
    assert data["servers"][0]["error"]


def test_E2E_T2_031_nvidia_driver_failure_surfaced(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="driver_fail")
    api_client.add_mock_server(ssh, name="DriverFailNode")
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["error"]

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("DriverFailNode").first.wait_for(state="visible")
    body = tracked_page.page.locator("body").inner_text()
    assert "nvidia" in body.lower() or "驱动" in body or "失败" in body
    tracked_page.assert_clean()


def test_E2E_T2_032_zero_memory_total_no_zero_division(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-zmem",
                "name": "Virtual GPU",
                "memory_used_mb": 0,
                "memory_total_mb": 0,
                "utilization_gpu": 0,
                "temperature_gpu": 40,
                "power_draw_w": 10.0,
                "power_limit_w": 50.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    st, _, data = api_client.get("/api/status")
    assert st == 200
    mp = data["servers"][0]["gpus"][0]["memory_percent"]
    assert mp is None or mp == 0.0


# ---------------------------------------------------------------------------
# Feature #7: GPU Process Tracking Boundaries (E2E-T2-033..037)
# ---------------------------------------------------------------------------


def test_E2E_T2_033_empty_processes_ui_shows_placeholder(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="NoProcNode")
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["gpus"][0]["processes"] == []
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .process-empty").filter(
        has_text=re.compile(r"暂无占用(?:显存的)?进程")
    ).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_034_vanished_pid_falls_back_to_unknown_user(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-vanish",
                "name": "RTX 4090",
                "memory_used_mb": 4096,
                "memory_total_mb": 24576,
                "utilization_gpu": 30,
                "temperature_gpu": 50,
                "power_draw_w": 150.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-vanish",
                "pid": 99999,
                "user": "ghost",
                "process_name": "python3",
                "used_memory_mb": 4096,
                "command": "python3 vanished.py",
            }
        ],
        vanished_pids=[99999],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    proc = data["servers"][0]["gpus"][0]["processes"][0]
    assert proc["pid"] == 99999
    assert proc["user"] == "unknown"
    assert "python3" in proc["command"]


def test_E2E_T2_035_process_command_with_commas_and_quotes(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    cmd = 'python -c "a=[1,2]" --gpus 0,1'
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-cmd",
                "name": "RTX 4090",
                "memory_used_mb": 4096,
                "memory_total_mb": 24576,
                "utilization_gpu": 30,
                "temperature_gpu": 50,
                "power_draw_w": 150.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-cmd",
                "pid": 2222,
                "user": "alice",
                "process_name": "python",
                "used_memory_mb": 4000,
                "command": cmd,
            }
        ],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["gpus"][0]["processes"][0]["command"] == cmd


def test_E2E_T2_036_process_na_used_memory(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-naproc",
                "name": "RTX 4090",
                "memory_used_mb": 1000,
                "memory_total_mb": 24576,
                "utilization_gpu": 20,
                "temperature_gpu": 50,
                "power_draw_w": 100.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-naproc",
                "pid": 3333,
                "user": "alice",
                "process_name": "python",
                "used_memory_mb": "[N/A]",
                "command": "python test.py",
            }
        ],
    )
    api_client.add_mock_server(ssh)
    st, _, data = api_client.get("/api/status")
    assert st == 200
    mem = data["servers"][0]["gpus"][0]["processes"][0]["used_memory_mb"]
    assert mem is None or mem == 0


def test_E2E_T2_037_unknown_gpu_uuid_in_compute_apps_ignored(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-real",
                "name": "RTX 4090",
                "memory_used_mb": 100,
                "memory_total_mb": 24576,
                "utilization_gpu": 0,
                "temperature_gpu": 35,
                "power_draw_w": 20.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-DOES-NOT-EXIST",
                "pid": 4444,
                "user": "alice",
                "process_name": "python",
                "used_memory_mb": 500,
                "command": "python orphan.py",
            }
        ],
    )
    api_client.add_mock_server(ssh)
    st, _, data = api_client.get("/api/status")
    assert st == 200
    assert data["servers"][0]["gpus"][0]["processes"] == []


# ---------------------------------------------------------------------------
# Feature #8: Host CPU, Memory & Disk Boundaries (E2E-T2-038..042)
# ---------------------------------------------------------------------------


def test_E2E_T2_038_missing_autodl_tmp_returns_only_root(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [{"mount": "/", "free_gb": 50.0, "total_gb": 100.0}],
            "autodl_same_mount": False,
        },
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    mounts = [d["mount"] for d in data["servers"][0]["host_metrics"]["disks"]]
    assert mounts == ["/"]


def test_E2E_T2_039_autodl_tmp_same_mount_deduplicated(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [{"mount": "/", "free_gb": 50.0, "total_gb": 100.0}],
            "autodl_same_mount": True,
        },
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    mounts = [d["mount"] for d in data["servers"][0]["host_metrics"]["disks"]]
    assert mounts == ["/"]


def test_E2E_T2_040_host_metrics_fail_gpus_still_intact(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy", host_metrics={"fail": True})
    api_client.add_mock_server(ssh)
    st, _, data = api_client.get("/api/status")
    assert st == 200
    srv = data["servers"][0]
    assert srv["online"] is True
    assert len(srv["gpus"]) == 1


def test_E2E_T2_041_df_long_filesystem_name_parsed(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [
                {
                    "mount": "/",
                    "free_gb": 75.0,
                    "total_gb": 150.0,
                    "filesystem": "/dev/mapper/ubuntu--vg-ubuntu--lv",
                }
            ]
        },
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    d = data["servers"][0]["host_metrics"]["disks"][0]
    assert d["free_gb"] == pytest.approx(75.0, abs=0.5)
    assert d["total_gb"] == pytest.approx(150.0, abs=0.5)


def test_E2E_T2_042_disk_100_percent_full(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [{"mount": "/", "free_gb": 0.0, "total_gb": 200.0}]
        },
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    d = data["servers"][0]["host_metrics"]["disks"][0]
    assert d["free_gb"] == 0.0
    assert d["used_percent"] == pytest.approx(100.0, abs=0.1)


# ---------------------------------------------------------------------------
# Feature #9: Local servers.json Storage Boundaries (E2E-T2-043..047)
# ---------------------------------------------------------------------------


def test_E2E_T2_043_missing_servers_json_auto_created(
    make_app: Callable[..., AppRunner], tmp_path: Path
) -> None:
    cfg = tmp_path / "auto_init.json"
    assert not cfg.exists()
    runner = make_app(config_path=cfg)
    assert cfg.is_file()
    raw = json.loads(cfg.read_text(encoding="utf-8"))
    assert raw["servers"] == []
    assert "settings" in raw
    _, _, health = ApiClient(runner.base_url).get("/api/health")
    assert health["server_count"] == 0


def test_E2E_T2_044_corrupted_servers_json_recovers_cleanly(
    make_app: Callable[..., AppRunner], tmp_path: Path
) -> None:
    cfg = tmp_path / "corrupt.json"
    cfg.write_text("{corrupted!!!", encoding="utf-8")
    runner = make_app(config_path=cfg)
    api = ApiClient(runner.base_url)
    st_h, _, _ = api.get("/api/health")
    st_s, _, d_s = api.get("/api/status")
    assert st_h == 200 and st_s == 200
    assert d_s["servers"] == []


def test_E2E_T2_045_utf8_cjk_emoji_in_servers_json(
    make_app: Callable[..., AppRunner],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    cfg = tmp_path / "utf8_servers.json"
    cfg.write_text(
        json.dumps(
            {
                "settings": {},
                "servers": [
                    {
                        "id": "srv_utf8",
                        "name": "GPU 机器①",
                        "group": "🏫 老师服务器",
                        "host": "127.0.0.1",
                        "port": allocate_free_port("127.0.0.1"),
                        "username": "root",
                        "auth_type": "password",
                        "password": "p",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    runner = make_app(config_path=cfg)
    _, _, listed = ApiClient(runner.base_url).get("/api/servers")
    assert listed["servers"][0]["name"] == "GPU 机器①"
    ui_goto_dashboard(tracked_page.page, runner.base_url)
    tracked_page.page.get_by_text("GPU 机器①").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_046_api_redacts_password_while_disk_plaintext(
    live_app: AppRunner, api_client: ApiClient
) -> None:
    api_client.post(
        "/api/servers",
        {
            "name": "SecretCheck",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "password",
            "password": "PlainTextOnDisk!",
        },
    )
    _, _, listed = api_client.get("/api/servers")
    pub = listed["servers"][0]
    assert pub["has_password"] is True
    assert "password" not in pub
    disk = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert disk["servers"][0]["password"] == "PlainTextOnDisk!"


def test_E2E_T2_047_concurrent_writes_keep_servers_json_valid(
    live_app: AppRunner,
) -> None:
    def _create(i: int) -> int:
        st, _, _ = ApiClient(live_app.base_url).post(
            "/api/servers",
            {
                "name": f"Conc-{i}",
                "host": "127.0.0.1",
                "port": 2200 + i,
                "username": "root",
                "auth_type": "password",
                "password": f"pw-{i}",
            },
        )
        return st

    def _settings(_i: int) -> int:
        st, _, _ = ApiClient(live_app.base_url).put(
            "/api/settings", {"idle_vram_percent": 15}
        )
        return st

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_create, i) for i in range(10)] + [
            pool.submit(_settings, i) for i in range(4)
        ]
        codes = [f.result() for f in futs]
    assert all(c in (200, 201) for c in codes)
    disk = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert len(disk["servers"]) == 10


# ---------------------------------------------------------------------------
# Feature #10: Template, Deps & Gitignore Boundaries (E2E-T2-048..052)
# ---------------------------------------------------------------------------


def test_E2E_T2_048_servers_example_json_placeholder_only(require_app: Path) -> None:
    txt = (require_app / "servers.example.json").read_text(encoding="utf-8")
    assert "BEGIN RSA PRIVATE KEY" not in txt
    assert "BEGIN OPENSSH PRIVATE KEY" not in txt
    data = json.loads(txt)
    for srv in data["servers"]:
        assert not srv["host"].startswith("127.0.0.1") or srv["password"] == "your_autodl_password"


def test_E2E_T2_049_requirements_no_heavyweight_frameworks(require_app: Path) -> None:
    reqs = (require_app / "requirements.txt").read_text(encoding="utf-8").lower()
    for banned in ("flask", "django", "fastapi", "uvicorn", "tornado"):
        assert banned not in reqs


def test_E2E_T2_050_gitignore_matching_rules(require_app: Path) -> None:
    patterns = [
        ln.strip()
        for ln in (require_app / ".gitignore").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]

    def _ignored(rel: str) -> bool:
        parts = rel.split("/")
        for pat in patterns:
            clean = pat.rstrip("/")
            if pat.endswith("/") and any(fnmatch.fnmatch(p, clean) for p in parts[:-1]):
                return True
            if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(parts[-1], pat):
                return True
        return False

    assert _ignored("servers.json")
    assert _ignored("__pycache__/x.pyc")
    assert not _ignored("servers.example.json")
    assert not _ignored("app.py")


def test_E2E_T2_051_app_runs_with_servers_example_json(
    require_app: Path, make_app: Callable[..., AppRunner], tmp_path: Path
) -> None:
    cfg = tmp_path / "from_example.json"
    cfg.write_text(
        (require_app / "servers.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    runner = make_app(config_path=cfg)
    st, _, data = ApiClient(runner.base_url).get("/api/servers")
    assert st == 200 and len(data["servers"]) >= 2


def test_E2E_T2_052_web_dir_clean_no_backend_or_agent_artifacts(require_app: Path) -> None:
    web_dir = require_app / "web"
    all_paths = list(web_dir.rglob("*"))
    assert all(p.suffix not in (".py", ".pyc") for p in all_paths)
    assert not any("node_modules" in p.parts for p in all_paths)
    assert not any(".agents" in p.parts for p in all_paths)


# ---------------------------------------------------------------------------
# Feature #11: AutoDL Parser Boundaries (E2E-T2-053..057)
# ---------------------------------------------------------------------------


def test_E2E_T2_053_parse_ssh_empty_whitespace_400_and_ui_hint(
    live_app: AppRunner, api_client: ApiClient, tracked_page: TrackedPage
) -> None:
    for blank in ("", "   "):
        st, _, data = api_client.post("/api/parse-ssh", {"command": blank})
        assert st == 400 and data["ok"] is False

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_and_save_server_modal(tracked_page.page, host="keep.host.local", save=False)
    ui_fill_autodl_command(tracked_page.page, "   ", click_parse=True)
    host_still = tracked_page.page.evaluate(
        "() => Array.from(document.querySelectorAll('input')).some(i => i.value === 'keep.host.local')"
    )
    assert host_still is True
    tracked_page.assert_clean()


@pytest.mark.parametrize(
    "bad_cmd",
    [
        pytest.param("https://autodl.com", id="E2E-T2-054-non-ssh-url"),
        pytest.param("ssh -p 0 root@host", id="E2E-T2-055-out-of-range-port"),
        pytest.param("ssh -p abc root@host", id="E2E-T2-056-non-numeric-port"),
    ],
)
def test_E2E_T2_054_056_parse_ssh_invalid_inputs_400(
    api_client: ApiClient, bad_cmd: str
) -> None:
    st, _, data = api_client.post("/api/parse-ssh", {"command": bad_cmd})
    assert st == 400 and data["ok"] is False


def test_E2E_T2_057_parse_ssh_quoted_multiline_no_500(api_client: ApiClient) -> None:
    st, _, data = api_client.post(
        "/api/parse-ssh", {"command": "  'ssh -p 38123 root@host' \n "}
    )
    assert st in (200, 400)
    assert "ok" in data


# ---------------------------------------------------------------------------
# Feature #12: Visual Server Management Boundaries (E2E-T2-058..062)
# ---------------------------------------------------------------------------


def test_E2E_T2_058_empty_host_or_username_400(api_client: ApiClient) -> None:
    for payload in (
        {"name": "NoHost", "host": "", "port": 22, "username": "root"},
        {"name": "NoUser", "host": "127.0.0.1", "port": 22, "username": ""},
    ):
        st, _, data = api_client.post("/api/servers", payload)
        assert st == 400 and data["ok"] is False


def test_E2E_T2_059_invalid_port_values_400(api_client: ApiClient) -> None:
    for bad_port in (0, 65536, -1, "abc"):
        st, _, data = api_client.post(
            "/api/servers",
            {"name": "BadPort", "host": "127.0.0.1", "port": bad_port, "username": "root"},
        )
        assert st == 400 and data["ok"] is False


def test_E2E_T2_060_put_blank_password_preserves_existing(
    live_app: AppRunner, api_client: ApiClient
) -> None:
    _, _, created = api_client.post(
        "/api/servers",
        {
            "name": "KeepPw",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "password",
            "password": "OriginalSecret!",
        },
    )
    sid = created["server"]["id"]
    for update in ({"name": "KeepPw2"}, {"password": ""}, {"password": None}):
        st, _, _ = api_client.put(f"/api/servers/{sid}", update)
        assert st == 200
        disk = json.loads(live_app.config_path.read_text(encoding="utf-8"))
        assert disk["servers"][0]["password"] == "OriginalSecret!"


def test_E2E_T2_061_duplicate_names_get_distinct_ids(api_client: ApiClient) -> None:
    _, _, s1 = api_client.post(
        "/api/servers",
        {"name": "DupName", "group": "G", "host": "127.0.0.1", "port": 22, "username": "root"},
    )
    _, _, s2 = api_client.post(
        "/api/servers",
        {"name": "DupName", "group": "G", "host": "127.0.0.2", "port": 22, "username": "root"},
    )
    assert s1["server"]["id"] != s2["server"]["id"]
    _, _, listed = api_client.get("/api/servers")
    assert len(listed["servers"]) == 2


def test_E2E_T2_062_ui_edit_cancel_does_not_mutate(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="UnchangedName")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_click_server_card_button(tracked_page.page, "UnchangedName", r"编辑")
    ui_fill_and_save_server_modal(tracked_page.page, name="ShouldNotSave", save=False)
    tracked_page.page.get_by_role("button", name=re.compile(r"取消|关闭|×")).first.click()
    _, _, listed = api_client.get("/api/servers")
    assert listed["servers"][0]["name"] == "UnchangedName"
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #13: Warm-Bright Sticker UI Boundaries (E2E-T2-063..067)
# ---------------------------------------------------------------------------


def test_E2E_T2_063_mobile_viewport_no_horizontal_overflow(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="MobileCard")
    tp = make_tracked_page(viewport={"width": 390, "height": 844})
    ui_goto_dashboard(tp.page, live_app.base_url)
    tp.page.get_by_text("MobileCard").first.wait_for(state="visible")
    overflow = tp.page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert overflow is True
    tp.assert_clean()


def test_E2E_T2_064_wide_viewport_multi_card_no_overlap(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    for i in range(3):
        ssh = make_mock_ssh(mode="idle")
        api_client.add_mock_server(ssh, name=f"WideCard-{i}")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("WideCard-2").first.wait_for(state="visible")
    # Verify all 3 rendered server cards have non-zero, pairwise non-overlapping bounding boxes
    boxes = []
    for i in range(3):
        card = ui_locate_server_card(tracked_page.page, f"WideCard-{i}")
        box = card.bounding_box()
        assert box is not None and box["width"] > 0 and box["height"] > 0
        boxes.append(box)
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            disjoint = (
                (a["x"] + a["width"] <= b["x"] + 1)
                or (b["x"] + b["width"] <= a["x"] + 1)
                or (a["y"] + a["height"] <= b["y"] + 1)
                or (b["y"] + b["height"] <= a["y"] + 1)
            )
            assert disjoint, f"Card {i} ({a}) overlaps Card {j} ({b})"
    tracked_page.assert_clean()


def test_E2E_T2_065_long_server_name_and_group_contained(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    long_name = "S" * 80
    long_group = "G" * 40
    api_client.add_mock_server(ssh, name=long_name, group=long_group)
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text(long_name[:20]).first.wait_for(state="visible")
    no_overflow = tracked_page.page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert no_overflow is True
    tracked_page.assert_clean()


def test_E2E_T2_066_eight_gpus_render_cleanly(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    gpus = [
        {
            "index": i,
            "uuid": f"GPU-8-{i}",
            "name": "NVIDIA A100-SXM4-80GB",
            "memory_used_mb": 4000 * i,
            "memory_total_mb": 81920,
            "utilization_gpu": 10 * i,
            "temperature_gpu": 40 + i,
            "power_draw_w": 150.0,
            "power_limit_w": 400.0,
        }
        for i in range(8)
    ]
    ssh = make_mock_ssh(gpus=gpus, processes=[])
    api_client.add_mock_server(ssh, name="OctoNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    for i in range(8):
        tracked_page.page.get_by_text(f"GPU {i}").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_067_no_external_js_framework_bundles(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    srcs = tracked_page.page.evaluate(
        "Array.from(document.querySelectorAll('script[src]')).map(s => s.getAttribute('src'))"
    )
    assert all(not s.startswith("http") for s in srcs)
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #14: Six Caps + Offline Font Boundaries (E2E-T2-068..072)
# ---------------------------------------------------------------------------


def test_E2E_T2_068_offline_external_blocked_zero_errors(
    live_app: AppRunner, make_tracked_page: Callable[..., TrackedPage]
) -> None:
    tp = make_tracked_page(
        viewport={"width": 1440, "height": 900}, offline_external=True
    )
    ui_goto_dashboard(tp.page, live_app.base_url)
    tp.assert_clean()


def test_E2E_T2_069_six_caps_font_face_loaded_offline(
    live_app: AppRunner, make_tracked_page: Callable[..., TrackedPage]
) -> None:
    tp = make_tracked_page(
        viewport={"width": 1440, "height": 900}, offline_external=True
    )
    ui_goto_dashboard(tp.page, live_app.base_url)
    loaded = tp.page.evaluate(
        """async () => {
            await document.fonts.ready;
            return Array.from(document.fonts)
                .filter(f => f.family.includes('Six Caps'))
                .some(f => f.status === 'loaded');
        }"""
    )
    assert loaded is True
    tp.assert_clean()


def test_E2E_T2_070_font_face_swap_display(require_app: Path) -> None:
    css = (require_app / "web" / "style.css").read_text(encoding="utf-8")
    assert "font-display" in css


def test_E2E_T2_071_extreme_gpu_metric_values_fit_without_clipping(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-max",
                "name": "RTX 4090",
                "memory_used_mb": 99999,
                "memory_total_mb": 99999,
                "utilization_gpu": 100,
                "temperature_gpu": 100,
                "power_draw_w": 999.9,
                "power_limit_w": 999.9,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="MaxMetrics")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("100%").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_072_mixed_emoji_cjk_ascii_badges_visible(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="BadgeVis")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    badge = tracked_page.page.get_by_text("空闲可抢").first
    badge.wait_for(state="visible")
    box = badge.bounding_box()
    assert box is not None and box["width"] > 0 and box["height"] > 0
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #15: Mascot & Cluster Mood Boundaries (E2E-T2-073..077)
# ---------------------------------------------------------------------------


def test_E2E_T2_073_online_server_zero_gpus_no_error(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="zero_gpus")
    api_client.add_mock_server(ssh, name="ZeroGPUNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("ZeroGPUNode").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_074_high_temp_prioritized_over_idle(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    s_idle = make_mock_ssh(mode="idle")
    s_hot = make_mock_ssh(mode="hot")
    api_client.add_mock_server(s_idle, name="IdleOne")
    api_client.add_mock_server(s_hot, name="HotOne")
    _, _, data = api_client.get("/api/status")
    assert data["summary"]["idle_gpus"] == 1
    assert data["summary"]["high_temp_gpus"] == 1
    assert data["summary"]["cluster_mood"] == "high_temp"


def test_E2E_T2_075_cluster_mood_transitions_in_place(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="MoodCycle")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#clusterMoodPill").get_by_text("😊").first.wait_for(
        state="visible"
    )

    for mode, emoji in (("busy", "💪"), ("hot", "🥵"), ("drop_banner", "😴")):
        if mode == "drop_banner":
            ssh.set_scenario(drop_banner=True)
            ssh.drop_connections()
        else:
            ssh.set_scenario(mode=mode)
        with tracked_page.page.expect_response(
            lambda r: "/api/status" in r.url and r.status == 200,
            timeout=15000,
        ):
            tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
        tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
            state="hidden", timeout=10000
        )
        tracked_page.page.locator("#clusterMoodPill").get_by_text(emoji).first.wait_for(
            state="visible"
        )
    tracked_page.assert_clean()


def test_E2E_T2_076_mascot_img_has_alt_and_sticker_frame(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    attrs = tracked_page.page.evaluate(
        """() => {
            const img = Array.from(document.querySelectorAll('img')).find(
                i => decodeURIComponent(i.getAttribute('src') || '').includes('头像.jpg')
            );
            if (!img) return null;
            const cs = getComputedStyle(img);
            return {
                alt: img.getAttribute('alt') || '',
                br: parseFloat(cs.borderTopLeftRadius || '0'),
            };
        }"""
    )
    assert attrs is not None
    assert attrs["alt"].strip() != ""
    assert attrs["br"] > 0
    tracked_page.assert_clean()


def test_E2E_T2_077_all_visible_images_loaded(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    imgs = tracked_page.page.evaluate(
        "Array.from(document.querySelectorAll('img')).map(i => ({complete: i.complete, w: i.naturalWidth}))"
    )
    assert imgs and all(i["complete"] and i["w"] > 0 for i in imgs)
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #16: Server Card & SSH Copy Boundaries (E2E-T2-078..082)
# ---------------------------------------------------------------------------


def test_E2E_T2_078_clipboard_rejection_handled_without_pageerror(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="ClipReject")
    tp = make_tracked_page(
        viewport={"width": 1440, "height": 900},
        extra_init_script=(
            "Object.defineProperty(navigator, 'clipboard', {value: {writeText: () => Promise.reject(new Error('denied'))}});"
        ),
    )
    ui_goto_dashboard(tp.page, live_app.base_url)
    ui_click_server_card_button(tp.page, "ClipReject", r"复制|SSH")
    assert tp.page_errors == []


def test_E2E_T2_079_ssh_command_port_22_vs_38123(api_client: ApiClient) -> None:
    _, _, s22 = api_client.post(
        "/api/servers",
        {"name": "P22", "host": "10.0.0.1", "port": 22, "username": "u"},
    )
    _, _, s38 = api_client.post(
        "/api/servers",
        {"name": "P38", "host": "10.0.0.2", "port": 38123, "username": "root"},
    )
    assert s22["server"]["ssh_command"] in ("ssh u@10.0.0.1", "ssh -p 22 u@10.0.0.1")
    assert s38["server"]["ssh_command"] == "ssh -p 38123 root@10.0.0.2"


def test_E2E_T2_080_null_host_metrics_renders_gracefully(
    live_app: AppRunner, api_client: ApiClient, tracked_page: TrackedPage
) -> None:
    api_client.post(
        "/api/servers",
        {
            "name": "NullMetricsNode",
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
        },
    )
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("NullMetricsNode").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_081_zero_latency_ms_displays_0_ms(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="ZeroLat")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    # Intercept /api/status to return latency_ms: 0 to verify falsy 0 handling in UI
    tracked_page.page.route(
        "**/api/status*",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    **api_client.get("/api/status")[2],
                    "servers": [
                        {**api_client.get("/api/status")[2]["servers"][0], "latency_ms": 0}
                    ],
                }
            ),
        ),
    )
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tracked_page.page.locator("#serverList .latency-pill").filter(
        has_text=re.compile(r"^⏱️\s*0\s*ms$")
    ).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_082_server_name_xss_escaped(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    xss = '<img src=x onerror="window.__xss=1">'
    api_client.add_mock_server(ssh, name=xss)
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text(xss).first.wait_for(state="visible")
    assert tracked_page.page.evaluate("window.__xss") is None
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #17: GPU Detail & Status Classification Boundaries (E2E-T2-083..087)
# ---------------------------------------------------------------------------


def test_E2E_T2_083_strict_less_than_10_percent_boundary(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "G0",
                "name": "RTX 4090",
                "memory_used_mb": 990,
                "memory_total_mb": 10000,
                "utilization_gpu": 9,
                "temperature_gpu": 40,
                "power_draw_w": 50.0,
                "power_limit_w": 450.0,
            },
            {
                "index": 1,
                "uuid": "G1",
                "name": "RTX 4090",
                "memory_used_mb": 1000,
                "memory_total_mb": 10000,
                "utilization_gpu": 0,
                "temperature_gpu": 40,
                "power_draw_w": 50.0,
                "power_limit_w": 450.0,
            },
            {
                "index": 2,
                "uuid": "G2",
                "name": "RTX 4090",
                "memory_used_mb": 0,
                "memory_total_mb": 10000,
                "utilization_gpu": 10,
                "temperature_gpu": 40,
                "power_draw_w": 50.0,
                "power_limit_w": 450.0,
            },
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    statuses = [g["status"] for g in data["servers"][0]["gpus"]]
    assert statuses == ["idle", "light", "light"]


def test_E2E_T2_084_hot_overrides_idle_at_0_percent(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "G-hot",
                "name": "RTX 4090",
                "memory_used_mb": 0,
                "memory_total_mb": 10000,
                "utilization_gpu": 0,
                "temperature_gpu": 85,
                "power_draw_w": 80.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    srv = data["servers"][0]
    assert srv["gpus"][0]["status"] == "hot"
    assert srv["idle_gpus"] == 0


def test_E2E_T2_085_null_gpu_sensors_no_nan_in_ui(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="na_sensors")
    api_client.add_mock_server(ssh, name="NullSensors")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body = tracked_page.page.locator("body").inner_text()
    assert "N/A" in body and "NaN" not in body
    tracked_page.assert_clean()


def test_E2E_T2_086_empty_processes_ui_label(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="EmptyProcs")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .process-empty").filter(
        has_text=re.compile(r"暂无占用(?:显存的)?进程")
    ).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_087_process_command_xss_escaped(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    xss_cmd = "<script>window.__xss=2</script>"
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "G-xss",
                "name": "RTX 4090",
                "memory_used_mb": 5000,
                "memory_total_mb": 24576,
                "utilization_gpu": 50,
                "temperature_gpu": 55,
                "power_draw_w": 180.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "G-xss",
                "pid": 8888,
                "user": "alice",
                "process_name": "python",
                "used_memory_mb": 4900,
                "command": xss_cmd,
            }
        ],
    )
    api_client.add_mock_server(ssh, name="ProcXSS")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text(xss_cmd).first.wait_for(state="visible")
    assert tracked_page.page.evaluate("window.__xss") is None
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #18: Filtering, Search & Auto-Refresh Boundaries (E2E-T2-088..092)
# ---------------------------------------------------------------------------


def test_E2E_T2_088_search_no_match_and_clear(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="SearchKeep")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    box = tracked_page.page.locator("input[type='search'], input[placeholder*='搜索']").first
    box.fill("ZZZ_NO_MATCH_999")
    assert (
        tracked_page.page.get_by_text("SearchKeep").count() == 0
        or not tracked_page.page.get_by_text("SearchKeep").first.is_visible()
    )
    box.fill("")
    tracked_page.page.get_by_text("SearchKeep").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_089_search_case_and_whitespace_tolerant(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="CaseSearchNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    box = tracked_page.page.locator("input[type='search'], input[placeholder*='搜索']").first
    box.fill("  rTx 4090  ")
    tracked_page.page.get_by_text("CaseSearchNode").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T2_090_only_idle_empty_filter_hint(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="AllBusyNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    toggle = tracked_page.page.get_by_label(re.compile(r"仅看有空闲卡"))
    if toggle.count() > 0:
        toggle.first.click()
    else:
        tracked_page.page.get_by_role("button", name=re.compile(r"仅看有空闲卡")).first.click()
    assert (
        tracked_page.page.get_by_text("AllBusyNode").count() == 0
        or not tracked_page.page.get_by_text("AllBusyNode").first.is_visible()
    )
    tracked_page.assert_clean()


def test_E2E_T2_091_rapid_refresh_clicks_no_duplicate_cards(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle", exec_delay_sec=0.5)
    api_client.add_mock_server(ssh, name="RapidNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    btn = tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first
    for _ in range(3):
        btn.click()
        tracked_page.page.wait_for_timeout(50)
    tracked_page.page.wait_for_load_state("networkidle")
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    assert tracked_page.page.get_by_text("RapidNode").count() == 1
    tracked_page.assert_clean()


def test_E2E_T2_092_delete_last_server_in_selected_group_resets_filter(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="idle")
    api_client.add_mock_server(s1, name="TempNode", group="TempGroup")
    api_client.add_mock_server(s2, name="MainNode", group="MainGroup")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    tracked_page.page.get_by_role("button", name=re.compile(r"TempGroup")).first.click()
    tracked_page.page.get_by_text("TempNode").first.wait_for(state="visible")

    ui_click_server_card_button(tracked_page.page, "TempNode", r"删除")
    confirm_btn = tracked_page.page.get_by_role("button", name=re.compile(r"确认删除|确认|确定"))
    if confirm_btn.count() > 0 and confirm_btn.first.is_visible():
        confirm_btn.first.click()
    tracked_page.page.wait_for_load_state("networkidle")
    tracked_page.page.get_by_text("MainNode").first.wait_for(state="visible", timeout=5000)
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #19: Custom Idle Threshold Boundaries (E2E-T2-093..097)
# ---------------------------------------------------------------------------


def test_E2E_T2_093_threshold_0_and_100_boundaries(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "G-b",
                "name": "RTX 4090",
                "memory_used_mb": 0,
                "memory_total_mb": 10000,
                "utilization_gpu": 0,
                "temperature_gpu": 35,
                "power_draw_w": 20.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)

    st0, _, _ = api_client.put(
        "/api/settings", {"idle_vram_percent": 0, "idle_util_percent": 0}
    )
    assert st0 == 200
    _, _, d0 = api_client.get("/api/status")
    assert d0["servers"][0]["idle_gpus"] == 0

    st100, _, _ = api_client.put(
        "/api/settings", {"idle_vram_percent": 100, "idle_util_percent": 100}
    )
    assert st100 == 200
    _, _, d100 = api_client.get("/api/status")
    assert d100["servers"][0]["idle_gpus"] == 1


def test_E2E_T2_094_out_of_range_settings_400(api_client: ApiClient) -> None:
    for bad_settings in (
        {"idle_vram_percent": -1},
        {"idle_util_percent": 101},
        {"high_temp_c": -10},
    ):
        st, _, data = api_client.put("/api/settings", bad_settings)
        assert st == 400 and data["ok"] is False


def test_E2E_T2_095_invalid_type_settings_400(api_client: ApiClient) -> None:
    for payload in ({"idle_vram_percent": "abc"}, {"high_temp_c": None}):
        st, _, data = api_client.put("/api/settings", payload)
        assert st == 400 and data["ok"] is False


def test_E2E_T2_096_ui_invalid_threshold_rejected(
    live_app: AppRunner, api_client: ApiClient, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(
        tracked_page.page, idle_vram_percent=150, expect_error=True
    )
    _, _, s = api_client.get("/api/settings")
    assert s["settings"]["idle_vram_percent"] == 10


def test_E2E_T2_097_partial_settings_update_preserves_other_keys(
    api_client: ApiClient,
) -> None:
    api_client.put("/api/settings", {"high_temp_c": 77})
    st, _, d = api_client.put("/api/settings", {"idle_vram_percent": 20})
    assert st == 200
    assert d["settings"]["idle_vram_percent"] == 20
    assert d["settings"]["high_temp_c"] == 77


# ---------------------------------------------------------------------------
# Feature #20: Notification & Sound Boundaries (E2E-T2-098..102)
# ---------------------------------------------------------------------------


def test_E2E_T2_098_no_repeat_spam_across_consecutive_idle_polls(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="NoSpamNode")
    api_client.put("/api/settings", {"notify_on_idle": True, "sound_on_idle": True})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("火力全开").first.wait_for(state="visible")

    ssh.set_scenario(mode="idle")
    for poll_idx in range(4):
        with tracked_page.page.expect_response(
            lambda r: "/api/status" in r.url and r.status == 200,
            timeout=15000,
        ):
            tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
        tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
            state="hidden", timeout=10000
        )
        tracked_page.page.locator("#serverList .gpu-status-cn").filter(
            has_text="空闲可抢"
        ).first.wait_for(state="visible", timeout=5000)
        if poll_idx == 0:
            alerts_1 = tracked_page.page.evaluate("window.__e2eAlerts")
            assert len(alerts_1["notifications"]) == 1
            assert len(alerts_1["audioOscillators"]) == 2
            assert all(
                o["started"] and o["stopped"] for o in alerts_1["audioOscillators"]
            )

    alerts = tracked_page.page.evaluate("window.__e2eAlerts")
    assert len(alerts["notifications"]) == 1
    assert len(alerts["audioOscillators"]) == 2
    tracked_page.assert_clean()


def test_E2E_T2_099_notification_denied_or_missing_no_error(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="DeniedNotif")
    api_client.put("/api/settings", {"notify_on_idle": True, "sound_on_idle": False})
    tp = make_tracked_page(
        viewport={"width": 1440, "height": 900},
        extra_init_script="window.__e2eInitialNotificationPermission = 'denied';",
    )
    ui_goto_dashboard(tp.page, live_app.base_url)
    ssh.set_scenario(mode="idle")
    with tp.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tp.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tp.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tp.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible", timeout=5000)
    assert tp.page.evaluate("window.__e2eAlerts.notifications") == []
    tp.assert_clean()


def test_E2E_T2_100_audio_context_throw_handled_without_error(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="AudioThrow")
    api_client.put("/api/settings", {"notify_on_idle": False, "sound_on_idle": True})
    tp = make_tracked_page(
        viewport={"width": 1440, "height": 900},
        extra_init_script=(
            "window.AudioContext = function() { throw new Error('blocked'); };"
            "window.webkitAudioContext = window.AudioContext;"
        ),
    )
    ui_goto_dashboard(tp.page, live_app.base_url)
    ssh.set_scenario(mode="idle")
    with tp.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tp.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tp.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tp.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible", timeout=5000)
    tp.assert_clean()


def test_E2E_T2_101_initial_load_already_idle_no_spam(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="AlreadyIdle")
    api_client.put("/api/settings", {"notify_on_idle": True, "sound_on_idle": True})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible", timeout=5000)
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tracked_page.page.wait_for_load_state("networkidle")
    assert tracked_page.page.evaluate("window.__e2eAlerts.notifications.length") <= 1
    tracked_page.assert_clean()


def test_E2E_T2_102_toggles_off_trigger_zero_alerts(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="AlertsOff")
    api_client.put("/api/settings", {"notify_on_idle": False, "sound_on_idle": False})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("火力全开").first.wait_for(state="visible")

    ssh.set_scenario(mode="idle")
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible", timeout=5000)
    alerts = tracked_page.page.evaluate("window.__e2eAlerts")
    assert alerts["notifications"] == []
    assert alerts["audioOscillators"] == []
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #21: Windows & macOS Launcher Boundaries (E2E-T2-103..107)
# ---------------------------------------------------------------------------


def test_E2E_T2_103_macos_launcher_strictly_lf_no_crlf(require_app: Path) -> None:
    raw = (require_app / "启动_macOS.command").read_bytes()
    assert b"\r\n" not in raw and b"\r" not in raw


def test_E2E_T2_104_windows_launcher_quotes_dp0(require_app: Path) -> None:
    txt = (require_app / "启动_Windows.bat").read_text(encoding="utf-8")
    assert '"%~dp0"' in txt or '"%~dp0app.py"' in txt


def test_E2E_T2_105_macos_launcher_quotes_dirname(require_app: Path) -> None:
    txt = (require_app / "启动_macOS.command").read_text(encoding="utf-8")
    assert '"$(dirname "$0")"' in txt


def test_E2E_T2_106_windows_launcher_missing_python_pauses(require_app: Path) -> None:
    txt = (require_app / "启动_Windows.bat").read_text(encoding="utf-8")
    assert "python.org/downloads" in txt
    assert "pause" in txt.lower()


def test_E2E_T2_107_macos_launcher_missing_python_exits_nonzero(require_app: Path) -> None:
    txt = (require_app / "启动_macOS.command").read_text(encoding="utf-8")
    assert "brew install python" in txt
    assert "exit 1" in txt
