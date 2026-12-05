"""Tier 1: 107 Isolated Happy-Path E2E Tests (E2E-T1-001 through E2E-T1-107).

Every test operates strictly through opaque-box external boundaries:
unmodified `app.py` subprocess, real HTTP/JSON & static requests, real Paramiko
Mock SSH Server(s), on-disk config/repo files, and Playwright headless Edge.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import pytest

from tests.e2e.app_runner import AppRunner, allocate_free_port
from tests.e2e.conftest import (
    ApiClient,
    TrackedPage,
    generate_ed25519_keypair,
    generate_rsa_keypair,
    ui_click_server_card_button,
    ui_fill_and_save_server_modal,
    ui_fill_autodl_command,
    ui_goto_dashboard,
    ui_open_add_server_modal,
    ui_open_settings_modal,
    ui_update_settings_modal,
)


# ---------------------------------------------------------------------------
# Feature #1: Local HTTP Server & Static Serving (E2E-T1-001..006)
# ---------------------------------------------------------------------------


def test_E2E_T1_001_static_root_html(api_client: ApiClient) -> None:
    status, headers, body = api_client.raw_request("GET", "/")
    assert status == 200
    assert headers.get("content-type", "").lower().startswith("text/html")
    text = body.decode("utf-8")
    assert "GPU VIEWER" in text
    assert "<html" in text.lower()


def test_E2E_T1_002_static_style_css(
    api_client: ApiClient, require_app: Path
) -> None:
    expected = (require_app / "web" / "style.css").read_bytes()
    for path in ("/style.css", "/web/style.css"):
        status, headers, body = api_client.raw_request("GET", path)
        assert status == 200
        assert "text/css" in headers.get("content-type", "").lower()
        assert body == expected


def test_E2E_T1_003_static_app_js(
    api_client: ApiClient, require_app: Path
) -> None:
    expected = (require_app / "web" / "app.js").read_bytes()
    for path in ("/app.js", "/web/app.js"):
        status, headers, body = api_client.raw_request("GET", path)
        assert status == 200
        assert "javascript" in headers.get("content-type", "").lower()
        assert body == expected


def test_E2E_T1_004_static_woff2_fonts(
    api_client: ApiClient, require_app: Path
) -> None:
    woff2_files = sorted((require_app / "web" / "fonts").glob("*.woff2"))
    assert woff2_files
    for wf in woff2_files:
        expected = wf.read_bytes()
        for prefix in ("/fonts/", "/web/fonts/"):
            status, headers, body = api_client.raw_request("GET", prefix + wf.name)
            assert status == 200
            ctype = headers.get("content-type", "").lower()
            assert "woff2" in ctype or "font" in ctype
            assert body == expected


def test_E2E_T1_005_static_avatar_jpg(
    api_client: ApiClient, require_app: Path
) -> None:
    expected = (require_app / "头像.jpg").read_bytes()
    assert len(expected) == 58106
    for path in (
        "/%E5%A4%B4%E5%83%8F.jpg",
        "/%e5%a4%b4%e5%83%8f.jpg",
        urllib.parse.quote("/头像.jpg", safe="/"),
        "/头像.jpg",
    ):
        status, headers, body = api_client.raw_request("GET", path)
        assert status == 200
        assert headers.get("content-type", "").lower().startswith("image/jpeg")
        assert body == expected


def test_E2E_T1_006_localhost_binding_and_concurrent_requests(
    make_app: Callable[..., AppRunner],
) -> None:
    port = allocate_free_port("127.0.0.1")
    runner = make_app(port=port)
    assert runner.host == "127.0.0.1"
    assert runner.port == port

    def _hit(_i: int) -> int:
        st, _, data = ApiClient(runner.base_url).get("/api/health")
        assert data.get("ok") is True
        return st

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(_hit, range(8)))
    assert statuses == [200] * 8


# ---------------------------------------------------------------------------
# Feature #2: HTTP API Specification (E2E-T1-007..012)
# ---------------------------------------------------------------------------


def test_E2E_T1_007_api_health(api_client: ApiClient) -> None:
    status, headers, data = api_client.get("/api/health")
    assert status == 200
    assert "application/json" in headers.get("content-type", "").lower()
    assert data["ok"] is True
    assert data["status"] == "healthy"
    assert isinstance(data["version"], str) and data["version"]
    assert isinstance(data["server_count"], int) and data["server_count"] >= 0


def test_E2E_T1_008_api_servers_list_schema(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="Schema Node", password="secret")
    status, headers, data = api_client.get("/api/servers")
    assert status == 200
    assert "application/json" in headers.get("content-type", "").lower()
    assert data["ok"] is True
    assert len(data["servers"]) == 1
    srv = data["servers"][0]
    for key in (
        "id",
        "name",
        "group",
        "host",
        "port",
        "username",
        "auth_type",
        "has_password",
        "key_path",
        "has_key_passphrase",
        "ssh_command",
    ):
        assert key in srv
    assert "password" not in srv
    assert "key_passphrase" not in srv


def test_E2E_T1_009_api_servers_test_valid(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy")
    status, _, data = api_client.post(
        "/api/servers/test",
        {
            "host": ssh.host,
            "port": ssh.ssh_port,
            "username": "root",
            "auth_type": "password",
            "password": "autodl123",
        },
    )
    assert status == 200
    assert data["ok"] is True
    res = data["result"]
    assert res["online"] is True
    assert isinstance(res["latency_ms"], int) and res["latency_ms"] >= 0
    assert res["error"] is None
    assert res["gpu_count"] == 1


def test_E2E_T1_010_api_status_schema(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh)
    status, _, data = api_client.get("/api/status")
    assert status == 200
    assert data["ok"] is True
    assert isinstance(data["timestamp"], str) and data["timestamp"]
    assert isinstance(data["settings"], dict)
    assert isinstance(data["summary"], dict)
    assert len(data["servers"]) == 1
    srv = data["servers"][0]
    assert srv["online"] is True
    assert len(srv["gpus"]) == 1


def test_E2E_T1_011_api_settings_get_and_put(api_client: ApiClient) -> None:
    st1, _, d1 = api_client.get("/api/settings")
    assert st1 == 200 and d1["ok"] is True
    st2, _, d2 = api_client.put(
        "/api/settings",
        {"idle_vram_percent": 15, "refresh_interval_sec": 30},
    )
    assert st2 == 200 and d2["ok"] is True
    assert d2["settings"]["idle_vram_percent"] == 15
    assert d2["settings"]["refresh_interval_sec"] == 30


def test_E2E_T1_012_api_contract_md_complete(require_app: Path) -> None:
    doc = (require_app / "API_CONTRACT.md").read_text(encoding="utf-8")
    assert len(doc.strip()) > 200
    for token in (
        "/api/health",
        "/api/servers",
        "/api/servers/test",
        "/api/parse-ssh",
        "/api/settings",
        "/api/status",
        "/头像.jpg",
        '"ok": false',
    ):
        assert token in doc


# ---------------------------------------------------------------------------
# Feature #3: Multi-Auth SSH Client (E2E-T1-013..017)
# ---------------------------------------------------------------------------


def test_E2E_T1_013_ssh_password_auth(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy", username="root", password="MyPassword!99")
    api_client.add_mock_server(ssh, username="root", password="MyPassword!99")
    st, _, data = api_client.get("/api/status")
    assert st == 200
    srv = data["servers"][0]
    assert srv["online"] is True
    assert srv["error"] is None
    assert len(srv["gpus"]) == 1


def test_E2E_T1_014_ssh_unencrypted_rsa_key(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any], tmp_path: Path
) -> None:
    priv, pub = generate_rsa_keypair(tmp_path, "id_rsa_plain")
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="root")
    api_client.add_mock_server(
        ssh, auth_type="key", password="", key_path=str(priv)
    )
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["online"] is True


def test_E2E_T1_015_ssh_unencrypted_ed25519_key(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any], tmp_path: Path
) -> None:
    priv, pub = generate_ed25519_keypair(tmp_path, "id_ed25519_plain")
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="labuser")
    api_client.add_mock_server(
        ssh, username="labuser", auth_type="key", password="", key_path=str(priv)
    )
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["online"] is True


def test_E2E_T1_016_ssh_passphrase_encrypted_key(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any], tmp_path: Path
) -> None:
    priv, pub = generate_ed25519_keypair(
        tmp_path, "id_ed25519_enc", passphrase="KeyPassphrase!42"
    )
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="root")
    api_client.add_mock_server(
        ssh,
        auth_type="key",
        password="",
        key_path=str(priv),
        key_passphrase="KeyPassphrase!42",
    )
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["online"] is True


def test_E2E_T1_017_ssh_tilde_home_key_path(
    make_app: Callable[..., AppRunner],
    make_mock_ssh: Callable[..., Any],
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home_dir"
    ssh_dir = fake_home / ".ssh"
    _, pub = generate_rsa_keypair(ssh_dir, "id_rsa_tilde")
    runner = make_app(
        config_path=tmp_path / "servers.json",
        extra_env={"USERPROFILE": str(fake_home), "HOME": str(fake_home)},
    )
    api = ApiClient(runner.base_url)
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="root")
    api.add_mock_server(
        ssh, auth_type="key", password="", key_path="~/.ssh/id_rsa_tilde"
    )
    _, _, data = api.get("/api/status")
    assert data["servers"][0]["online"] is True


# ---------------------------------------------------------------------------
# Feature #4: Connection Pooling & Reuse (E2E-T1-018..022)
# ---------------------------------------------------------------------------


def test_E2E_T1_018_pool_reuses_ssh_connection(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh)
    for _ in range(3):
        st, _, data = api_client.get("/api/status")
        assert st == 200
        assert data["servers"][0]["online"] is True
    stats = ssh.stats()
    assert stats["auth_count"] == 1
    assert stats["exec_count"] >= 3


def test_E2E_T1_019_pool_invalidated_on_put(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh1 = make_mock_ssh(mode="idle")
    ssh2 = make_mock_ssh(
        mode="busy",
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-A100",
                "name": "NVIDIA A100-SXM4-80GB",
                "memory_used_mb": 40000,
                "memory_total_mb": 81920,
                "utilization_gpu": 90,
                "temperature_gpu": 68,
                "power_draw_w": 320.0,
                "power_limit_w": 400.0,
            }
        ],
    )
    srv = api_client.add_mock_server(ssh1, name="Pooled Node")
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["gpus"][0]["name"] == "NVIDIA GeForce RTX 4090"

    st_put, _, _ = api_client.put(
        f"/api/servers/{srv['id']}", {"port": ssh2.ssh_port}
    )
    assert st_put == 200

    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["gpus"][0]["name"] == "NVIDIA A100-SXM4-80GB"
    assert ssh2.stats()["auth_count"] == 1


def test_E2E_T1_020_pool_evicted_on_delete(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="idle")
    srv = api_client.add_mock_server(ssh)
    api_client.get("/api/status")
    exec_before = ssh.stats()["exec_count"]

    st_del, _, d_del = api_client.delete(f"/api/servers/{srv['id']}")
    assert st_del == 200 and d_del["deleted_id"] == srv["id"]

    _, _, d_status = api_client.get("/api/status")
    assert d_status["servers"] == []
    assert ssh.stats()["exec_count"] == exec_before


def test_E2E_T1_021_pool_concurrent_status_requests(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh)

    def _poll(_i: int) -> bool:
        st, _, data = ApiClient(api_client.base_url).get("/api/status")
        return st == 200 and data["servers"][0]["online"] is True

    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(_poll, range(5)))
    assert all(results)


def test_E2E_T1_022_test_connection_does_not_break_pool(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy")
    srv = api_client.add_mock_server(ssh)
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["online"] is True

    st_test, _, d_test = api_client.post("/api/servers/test", {"id": srv["id"]})
    assert st_test == 200 and d_test["result"]["online"] is True

    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["online"] is True


# ---------------------------------------------------------------------------
# Feature #5: Parallel Collection & Error Isolation (E2E-T1-023..027)
# ---------------------------------------------------------------------------


def test_E2E_T1_023_parallel_polling_faster_than_serial(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    servers = [
        make_mock_ssh(mode="idle", exec_delay_sec=0.35) for _ in range(4)
    ]
    for i, ssh in enumerate(servers):
        api_client.add_mock_server(ssh, name=f"Parallel-{i}")
    # Warm up pool connections first so we time command execution parallelism
    api_client.get("/api/status")

    t0 = time.monotonic()
    st, _, data = api_client.get("/api/status")
    elapsed = time.monotonic() - t0
    assert st == 200
    assert len(data["servers"]) == 4
    assert all(s["online"] for s in data["servers"])
    assert elapsed < 1.15, f"Expected parallel poll < 1.15s (serial >= 1.4s), got {elapsed:.2f}s"


def test_E2E_T1_024_closed_port_isolated(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh_ok = make_mock_ssh(mode="idle")
    closed_port = allocate_free_port("127.0.0.1")
    api_client.add_mock_server(ssh_ok, name="Healthy")
    api_client.post(
        "/api/servers",
        {
            "name": "ClosedPort",
            "host": "127.0.0.1",
            "port": closed_port,
            "username": "root",
            "auth_type": "password",
            "password": "x",
        },
    )
    _, _, data = api_client.get("/api/status")
    by_name = {s["name"]: s for s in data["servers"]}
    assert by_name["Healthy"]["online"] is True
    assert by_name["ClosedPort"]["online"] is False
    assert by_name["ClosedPort"]["error"]


def test_E2E_T1_025_wrong_password_isolated(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh_ok = make_mock_ssh(mode="idle")
    ssh_bad = make_mock_ssh(mode="busy", password="correct-password")
    api_client.add_mock_server(ssh_ok, name="GoodAuth")
    api_client.add_mock_server(ssh_bad, name="BadAuth", password="wrong-password")
    _, _, data = api_client.get("/api/status")
    by_name = {s["name"]: s for s in data["servers"]}
    assert by_name["GoodAuth"]["online"] is True
    assert by_name["BadAuth"]["online"] is False
    assert by_name["BadAuth"]["error"]


def test_E2E_T1_026_latency_ms_online_vs_offline(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh_ok = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh_ok, name="OnlineNode")
    api_client.post(
        "/api/servers",
        {
            "name": "OfflineNode",
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
            "auth_type": "password",
            "password": "x",
        },
    )
    _, _, data = api_client.get("/api/status")
    by_name = {s["name"]: s for s in data["servers"]}
    assert isinstance(by_name["OnlineNode"]["latency_ms"], int)
    assert by_name["OnlineNode"]["latency_ms"] >= 0
    assert by_name["OfflineNode"]["latency_ms"] is None or isinstance(
        by_name["OfflineNode"]["latency_ms"], int
    )


def test_E2E_T1_027_summary_online_offline_counts(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="busy")
    api_client.add_mock_server(s1, name="N1")
    api_client.add_mock_server(s2, name="N2")
    api_client.post(
        "/api/servers",
        {
            "name": "N3",
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
            "auth_type": "password",
            "password": "x",
        },
    )
    _, _, data = api_client.get("/api/status")
    summary = data["summary"]
    assert summary["total_servers"] == 3
    assert summary["online_servers"] == 2
    assert summary["offline_servers"] == 1


# ---------------------------------------------------------------------------
# Feature #6: Per-GPU nvidia-smi Parsing (E2E-T1-028..032)
# ---------------------------------------------------------------------------


def test_E2E_T1_028_parse_single_gpu_fields(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-aaa",
                "name": "NVIDIA GeForce RTX 4090",
                "memory_used_mb": 2048,
                "memory_total_mb": 24576,
                "utilization_gpu": 15,
                "temperature_gpu": 48,
                "power_draw_w": 85.2,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    g = data["servers"][0]["gpus"][0]
    assert g["index"] == 0
    assert g["uuid"] == "GPU-aaa"
    assert g["name"] == "NVIDIA GeForce RTX 4090"
    assert g["memory_used_mb"] == 2048
    assert g["memory_total_mb"] == 24576
    assert g["utilization_gpu"] == 15
    assert g["temperature_gpu"] == 48
    assert g["power_draw_w"] == pytest.approx(85.2, abs=0.05)
    assert g["power_limit_w"] == pytest.approx(450.0, abs=0.05)


def test_E2E_T1_029_parse_four_gpus_ordered(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    gpus = [
        {
            "index": idx,
            "uuid": f"GPU-{idx}",
            "name": "NVIDIA A100-SXM4-80GB",
            "memory_used_mb": 1000 * (idx + 1),
            "memory_total_mb": 81920,
            "utilization_gpu": 10 * idx,
            "temperature_gpu": 40 + idx,
            "power_draw_w": 100.0,
            "power_limit_w": 400.0,
        }
        for idx in range(4)
    ]
    ssh = make_mock_ssh(gpus=gpus, processes=[])
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    srv = data["servers"][0]
    assert srv["total_gpus"] == 4
    assert [g["index"] for g in srv["gpus"]] == [0, 1, 2, 3]


def test_E2E_T1_030_parse_decimal_wattage(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-watt",
                "name": "RTX 4090",
                "memory_used_mb": 1024,
                "memory_total_mb": 24576,
                "utilization_gpu": 5,
                "temperature_gpu": 40,
                "power_draw_w": 42.75,
                "power_limit_w": 300.50,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    g = data["servers"][0]["gpus"][0]
    assert g["power_draw_w"] == pytest.approx(42.75, abs=0.01)
    assert g["power_limit_w"] == pytest.approx(300.5, abs=0.01)


def test_E2E_T1_031_memory_percent_calculation(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-mem",
                "name": "RTX 4090",
                "memory_used_mb": 6144,
                "memory_total_mb": 24576,
                "utilization_gpu": 10,
                "temperature_gpu": 42,
                "power_draw_w": 60.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["gpus"][0]["memory_percent"] == pytest.approx(25.0, abs=0.1)


def test_E2E_T1_032_preserve_gpu_model_strings_in_ui(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-a100",
                "name": "NVIDIA A100-SXM4-80GB",
                "memory_used_mb": 1000,
                "memory_total_mb": 81920,
                "utilization_gpu": 5,
                "temperature_gpu": 40,
                "power_draw_w": 70.0,
                "power_limit_w": 400.0,
            },
            {
                "index": 1,
                "uuid": "GPU-v100",
                "name": "Tesla V100-PCIE-32GB",
                "memory_used_mb": 1000,
                "memory_total_mb": 32768,
                "utilization_gpu": 5,
                "temperature_gpu": 40,
                "power_draw_w": 70.0,
                "power_limit_w": 250.0,
            },
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="Model Check Node")
    _, _, data = api_client.get("/api/status")
    names = [g["name"] for g in data["servers"][0]["gpus"]]
    assert names == ["NVIDIA A100-SXM4-80GB", "Tesla V100-PCIE-32GB"]

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("NVIDIA A100-SXM4-80GB").first.wait_for(state="visible")
    tracked_page.page.get_by_text("Tesla V100-PCIE-32GB").first.wait_for(state="visible")
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #7: GPU Process Tracking (E2E-T1-033..037)
# ---------------------------------------------------------------------------


def test_E2E_T1_033_process_join_gpu_and_ps(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-aaa",
                "name": "RTX 4090",
                "memory_used_mb": 10240,
                "memory_total_mb": 24576,
                "utilization_gpu": 80,
                "temperature_gpu": 65,
                "power_draw_w": 250.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-aaa",
                "pid": 12345,
                "user": "alice",
                "process_name": "python",
                "used_memory_mb": 10240,
                "command": "python train.py --epochs 100",
            }
        ],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    procs = data["servers"][0]["gpus"][0]["processes"]
    assert procs == [
        {
            "pid": 12345,
            "user": "alice",
            "used_memory_mb": 10240,
            "command": "python train.py --epochs 100",
        }
    ]


def test_E2E_T1_034_processes_mapped_per_gpu_uuid(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": i,
                "uuid": f"GPU-{i}",
                "name": "RTX 4090",
                "memory_used_mb": 5000 if i != 1 else 100,
                "memory_total_mb": 24576,
                "utilization_gpu": 50 if i != 1 else 0,
                "temperature_gpu": 50,
                "power_draw_w": 150.0,
                "power_limit_w": 450.0,
            }
            for i in range(3)
        ],
        processes=[
            {
                "gpu_uuid": "GPU-0",
                "pid": 101,
                "user": "u0",
                "process_name": "python",
                "used_memory_mb": 4000,
                "command": "python a.py",
            },
            {
                "gpu_uuid": "GPU-2",
                "pid": 202,
                "user": "u2",
                "process_name": "python",
                "used_memory_mb": 4500,
                "command": "python b.py",
            },
        ],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    gpus = data["servers"][0]["gpus"]
    assert [p["pid"] for p in gpus[0]["processes"]] == [101]
    assert gpus[1]["processes"] == []
    assert [p["pid"] for p in gpus[2]["processes"]] == [202]


def test_E2E_T1_035_compute_apps_uses_used_memory_flag(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh)
    api_client.get("/api/status")
    cmds = " ".join(ssh.stats()["last_commands"])
    assert "used_memory" in cmds
    assert "used_gpu_memory" not in cmds


def test_E2E_T1_036_process_multi_flag_command_in_ui(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    cmd = "torchrun --nproc_per_node=4 main.py --lr 3e-4"
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-torch",
                "name": "RTX 4090",
                "memory_used_mb": 12000,
                "memory_total_mb": 24576,
                "utilization_gpu": 80,
                "temperature_gpu": 66,
                "power_draw_w": 280.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-torch",
                "pid": 7777,
                "user": "ml",
                "process_name": "torchrun",
                "used_memory_mb": 11500,
                "command": cmd,
            }
        ],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["gpus"][0]["processes"][0]["command"] == cmd

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text(cmd, exact=False).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T1_037_long_username_not_truncated(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    long_user = "researcher_long_name_01"
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-u",
                "name": "RTX 4090",
                "memory_used_mb": 8000,
                "memory_total_mb": 24576,
                "utilization_gpu": 60,
                "temperature_gpu": 60,
                "power_draw_w": 200.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-u",
                "pid": 5555,
                "user": long_user,
                "process_name": "python",
                "used_memory_mb": 7800,
                "command": "python longuser.py",
            }
        ],
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["gpus"][0]["processes"][0]["user"] == long_user


# ---------------------------------------------------------------------------
# Feature #8: Host CPU, Memory & Disk Free Space (E2E-T1-038..042)
# ---------------------------------------------------------------------------


def test_E2E_T1_038_host_cpu_percent_delta(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={"cpu_percent": 37.5, "memory_used_mb": 16384, "memory_total_mb": 65536},
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    cpu = data["servers"][0]["host_metrics"]["cpu_percent"]
    assert isinstance(cpu, (int, float))
    assert 35.0 <= cpu <= 40.0


def test_E2E_T1_039_host_memory_metrics(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={"cpu_percent": 20.0, "memory_used_mb": 16384, "memory_total_mb": 65536},
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    hm = data["servers"][0]["host_metrics"]
    assert hm["memory_total_mb"] == pytest.approx(65536, abs=10)
    assert hm["memory_used_mb"] == pytest.approx(16384, abs=10)
    assert hm["memory_percent"] == pytest.approx(25.0, abs=0.5)


def test_E2E_T1_040_host_disk_root_mount(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [{"mount": "/", "free_gb": 40.0, "total_gb": 100.0}]
        },
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    disks = data["servers"][0]["host_metrics"]["disks"]
    root_disk = next(d for d in disks if d["mount"] == "/")
    assert root_disk["free_gb"] == pytest.approx(40.0, abs=0.5)
    assert root_disk["total_gb"] == pytest.approx(100.0, abs=0.5)
    assert root_disk["used_percent"] == pytest.approx(60.0, abs=0.5)


def test_E2E_T1_041_host_disk_root_and_autodl_tmp(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [
                {"mount": "/", "free_gb": 40.0, "total_gb": 100.0, "filesystem": "/dev/vda1"},
                {"mount": "/root/autodl-tmp", "free_gb": 120.0, "total_gb": 200.0, "filesystem": "/dev/vdb1"},
            ]
        },
    )
    api_client.add_mock_server(ssh)
    _, _, data = api_client.get("/api/status")
    by_mount = {d["mount"]: d for d in data["servers"][0]["host_metrics"]["disks"]}
    assert "/" in by_mount and "/root/autodl-tmp" in by_mount
    assert by_mount["/root/autodl-tmp"]["free_gb"] == pytest.approx(120.0, abs=0.5)
    assert by_mount["/root/autodl-tmp"]["total_gb"] == pytest.approx(200.0, abs=0.5)


def test_E2E_T1_042_host_metrics_rendered_in_ui(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "cpu_percent": 37.5,
            "memory_used_mb": 16384,
            "memory_total_mb": 65536,
            "disks": [
                {"mount": "/", "free_gb": 40.0, "total_gb": 100.0, "filesystem": "/dev/vda1"},
                {"mount": "/root/autodl-tmp", "free_gb": 120.0, "total_gb": 200.0, "filesystem": "/dev/vdb1"},
            ],
        },
    )
    api_client.add_mock_server(ssh, name="HostMetricsUI")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body_text = tracked_page.page.locator("body").inner_text()
    assert "37.5" in body_text or "38" in body_text
    assert "/root/autodl-tmp" in body_text
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #9: Local servers.json Plaintext Storage (E2E-T1-043..047)
# ---------------------------------------------------------------------------


def test_E2E_T1_043_plaintext_password_saved_to_disk(
    live_app: AppRunner, api_client: ApiClient
) -> None:
    api_client.post(
        "/api/servers",
        {
            "name": "PlainPassNode",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "password",
            "password": "MyPlainPass!123",
        },
    )
    raw = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert raw["servers"][0]["password"] == "MyPlainPass!123"


def test_E2E_T1_044_plaintext_key_passphrase_saved_to_disk(
    live_app: AppRunner, api_client: ApiClient
) -> None:
    api_client.post(
        "/api/servers",
        {
            "name": "PlainKeyNode",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "key",
            "key_path": "~/.ssh/id_ed25519",
            "key_passphrase": "KeySecret42",
        },
    )
    raw = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert raw["servers"][0]["key_passphrase"] == "KeySecret42"


def test_E2E_T1_045_put_persists_across_app_restart(
    make_app: Callable[..., AppRunner], tmp_path: Path
) -> None:
    cfg = tmp_path / "persist_servers.json"
    r1 = make_app(config_path=cfg)
    api1 = ApiClient(r1.base_url)
    _, _, created = api1.post(
        "/api/servers",
        {
            "name": "BeforeName",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "password",
            "password": "p1",
        },
    )
    sid = created["server"]["id"]
    api1.put(f"/api/servers/{sid}", {"name": "AfterName", "password": "p2"})
    r1.stop()

    r2 = make_app(config_path=cfg)
    api2 = ApiClient(r2.base_url)
    _, _, listed = api2.get("/api/servers")
    assert listed["servers"][0]["name"] == "AfterName"
    raw = json.loads(cfg.read_text(encoding="utf-8"))
    assert raw["servers"][0]["password"] == "p2"


def test_E2E_T1_046_delete_removes_from_servers_json(
    live_app: AppRunner, api_client: ApiClient
) -> None:
    _, _, created = api_client.post(
        "/api/servers",
        {
            "name": "ToDelete",
            "host": "127.0.0.1",
            "port": 22,
            "username": "root",
            "auth_type": "password",
            "password": "p",
        },
    )
    sid = created["server"]["id"]
    api_client.delete(f"/api/servers/{sid}")
    raw = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert raw["servers"] == []
    _, _, listed = api_client.get("/api/servers")
    assert listed["servers"] == []


def test_E2E_T1_047_settings_persist_across_restart(
    make_app: Callable[..., AppRunner], tmp_path: Path
) -> None:
    cfg = tmp_path / "persist_settings.json"
    r1 = make_app(config_path=cfg)
    ApiClient(r1.base_url).put("/api/settings", {"idle_vram_percent": 25})
    r1.stop()

    raw = json.loads(cfg.read_text(encoding="utf-8"))
    assert raw["settings"]["idle_vram_percent"] == 25

    r2 = make_app(config_path=cfg)
    _, _, d2 = ApiClient(r2.base_url).get("/api/settings")
    assert d2["settings"]["idle_vram_percent"] == 25


# ---------------------------------------------------------------------------
# Feature #10: Template, Deps & Gitignore (E2E-T1-048..052)
# ---------------------------------------------------------------------------


def test_E2E_T1_048_servers_example_json_valid(require_app: Path) -> None:
    data = json.loads((require_app / "servers.example.json").read_text(encoding="utf-8"))
    assert isinstance(data.get("servers"), list) and len(data["servers"]) >= 2
    auth_types = {s.get("auth_type") for s in data["servers"]}
    assert "password" in auth_types
    assert "key" in auth_types


def test_E2E_T1_049_requirements_txt_has_paramiko(require_app: Path) -> None:
    txt = (require_app / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "paramiko" in txt


def test_E2E_T1_050_gitignore_ignores_servers_json(require_app: Path) -> None:
    lines = [
        ln.strip()
        for ln in (require_app / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert "servers.json" in lines


def test_E2E_T1_051_gitignore_ignores_python_caches(require_app: Path) -> None:
    txt = (require_app / ".gitignore").read_text(encoding="utf-8")
    assert "__pycache__/" in txt
    assert "*.py[cod]" in txt or "*.pyc" in txt


def test_E2E_T1_052_original_docs_and_avatar_intact(require_app: Path) -> None:
    doc = require_app / "项目说明文档.md"
    avatar = require_app / "头像.jpg"
    assert doc.is_file() and len(doc.read_text(encoding="utf-8").splitlines()) == 145
    assert avatar.is_file() and avatar.stat().st_size == 58106


# ---------------------------------------------------------------------------
# Feature #11: AutoDL SSH Command One-Click Parser (E2E-T1-053..057)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cmd", "exp_host", "exp_port", "exp_user"),
    [
        pytest.param(
            "ssh -p 38123 root@connect.bjb1.seetacloud.com",
            "connect.bjb1.seetacloud.com",
            38123,
            "root",
            id="E2E-T1-053-autodl-space-p",
        ),
        pytest.param(
            "ssh -p38123 root@192.168.1.50",
            "192.168.1.50",
            38123,
            "root",
            id="E2E-T1-054-autodl-attached-p",
        ),
        pytest.param(
            "ssh ubuntu@gpu.lab.edu -p 2222",
            "gpu.lab.edu",
            2222,
            "ubuntu",
            id="E2E-T1-055-trailing-p",
        ),
        pytest.param(
            "ssh root@10.0.0.5",
            "10.0.0.5",
            22,
            "root",
            id="E2E-T1-056-default-port-22",
        ),
    ],
)
def test_E2E_T1_053_056_parse_ssh_formats(
    api_client: ApiClient,
    cmd: str,
    exp_host: str,
    exp_port: int,
    exp_user: str,
) -> None:
    st, _, data = api_client.post("/api/parse-ssh", {"command": cmd})
    assert st == 200 and data["ok"] is True
    parsed = data["parsed"]
    assert parsed["host"] == exp_host
    assert parsed["port"] == exp_port
    assert parsed["username"] == exp_user
    assert parsed["ssh_command"]


def test_E2E_T1_057_ui_autodl_parse_populates_fields(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_autodl_command(
        tracked_page.page,
        "ssh -i ~/.ssh/id_rsa -o StrictHostKeyChecking=no -p 2222 ubuntu@10.0.0.5",
    )
    vals = tracked_page.page.evaluate(
        """() => {
            const inputs = Array.from(document.querySelectorAll('input'));
            return inputs.map(i => ({name: i.name || i.id, val: i.value}));
        }"""
    )
    joined = " ".join(v["val"] for v in vals)
    assert "10.0.0.5" in joined
    assert "2222" in joined
    assert "ubuntu" in joined
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #12: Visual Server Management & Grouping (E2E-T1-058..062)
# ---------------------------------------------------------------------------


def test_E2E_T1_058_ui_add_password_server(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="My AutoDL 4090",
        group="☁️ AutoDL",
        host=ssh.host,
        port=ssh.ssh_port,
        username="root",
        auth_type="password",
        password="autodl123",
    )
    tracked_page.page.get_by_text("My AutoDL 4090").first.wait_for(state="visible")
    tracked_page.page.get_by_text("☁️ AutoDL").first.wait_for(state="visible")
    _, _, servers = api_client.get("/api/servers")
    assert len(servers["servers"]) == 1
    tracked_page.assert_clean()


def test_E2E_T1_059_ui_add_key_server_with_passphrase(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    priv, pub = generate_ed25519_keypair(tmp_path, "ui_key", passphrase="ui-secret")
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="root")

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="Lab Key Server",
        group="🏫 老师服务器",
        host=ssh.host,
        port=ssh.ssh_port,
        username="root",
        auth_type="key",
        key_path=str(priv),
        key_passphrase="ui-secret",
    )
    tracked_page.page.get_by_text("Lab Key Server").first.wait_for(state="visible")
    tracked_page.page.get_by_text("🏫 老师服务器").first.wait_for(state="visible")
    _, _, listed = api_client.get("/api/servers")
    assert listed["servers"][0]["auth_type"] == "key"
    tracked_page.assert_clean()


def test_E2E_T1_060_ui_edit_server_name_and_group(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="OldServerName", group="默认分组")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("OldServerName").first.wait_for(state="visible")

    ui_click_server_card_button(tracked_page.page, "OldServerName", r"编辑")
    ui_fill_and_save_server_modal(
        tracked_page.page, name="RenamedServer", group="🖥️ 实验室集群"
    )
    tracked_page.page.get_by_text("RenamedServer").first.wait_for(state="visible")
    tracked_page.page.get_by_text("🖥️ 实验室集群").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T1_061_ui_delete_server(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="DeleteMeNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("DeleteMeNode").first.wait_for(state="visible")

    ui_click_server_card_button(tracked_page.page, "DeleteMeNode", r"删除")
    confirm_btn = tracked_page.page.get_by_role("button", name=re.compile(r"确认删除|确认|确定"))
    if confirm_btn.count() > 0 and confirm_btn.first.is_visible():
        with tracked_page.page.expect_response(
            lambda r: "/api/servers/" in r.url
            and r.request.method == "DELETE"
            and r.status == 200,
            timeout=10000,
        ):
            confirm_btn.first.click()
    tracked_page.page.locator("#serverList").get_by_text("DeleteMeNode").wait_for(
        state="hidden", timeout=5000
    )
    _, _, listed = api_client.get("/api/servers")
    assert listed["servers"] == []
    tracked_page.assert_clean()


def test_E2E_T1_062_ui_test_connection_in_modal(
    live_app: AppRunner,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="TestBtnNode",
        host=ssh.host,
        port=ssh.ssh_port,
        username="root",
        auth_type="password",
        password="autodl123",
        save=False,
    )
    with tracked_page.page.expect_response(
        lambda r: "/api/servers/test" in r.url
        and r.request.method == "POST"
        and r.status == 200,
        timeout=10000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"测试连接")).first.click()
    tracked_page.page.locator("#testConnResult").filter(
        has_text=re.compile(r"在线|成功|ms|GPU", re.I)
    ).wait_for(state="visible", timeout=10000)
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #13: Claude Warm-Bright Sticker UI (E2E-T1-063..067)
# ---------------------------------------------------------------------------


def test_E2E_T1_063_warm_bright_body_background(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    bg = tracked_page.page.evaluate("getComputedStyle(document.body).backgroundColor")
    assert bg == "rgb(250, 247, 242)"
    tracked_page.assert_clean()


def test_E2E_T1_064_sticker_card_styles(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="StickerCardNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("StickerCardNode").first.wait_for(state="visible")
    styles = tracked_page.page.evaluate(
        """(name) => {
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            let n;
            while ((n = walker.nextNode())) {
                if (n.textContent && n.textContent.includes(name)) {
                    let el = n.parentElement;
                    while (el && el !== document.body) {
                        const cs = getComputedStyle(el);
                        if (cs.backgroundColor === 'rgb(255, 253, 249)') {
                            return {
                                bg: cs.backgroundColor,
                                bw: cs.borderTopWidth,
                                bc: cs.borderTopColor,
                                br: parseFloat(cs.borderTopLeftRadius),
                                shadow: cs.boxShadow,
                            };
                        }
                        el = el.parentElement;
                    }
                }
            }
            return null;
        }""",
        "StickerCardNode",
    )
    assert styles is not None
    assert styles["bg"] == "rgb(255, 253, 249)"
    assert styles["bw"] == "2px"
    assert styles["bc"] in ("rgb(230, 221, 208)", "rgb(216, 204, 184)")
    assert 18.0 <= styles["br"] <= 22.0
    assert "0px 4px 0px" in styles["shadow"]
    tracked_page.assert_clean()


def test_E2E_T1_065_primary_cta_terracotta_color(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    btn = tracked_page.page.get_by_role("button", name=re.compile(r"添加服务器")).first
    bg = btn.evaluate("el => getComputedStyle(el).backgroundColor")
    assert bg == "rgb(217, 119, 87)"
    tracked_page.assert_clean()


def test_E2E_T1_066_status_badge_palette_tokens(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s_idle = make_mock_ssh(mode="idle")
    s_light = make_mock_ssh(mode="light")
    s_busy = make_mock_ssh(mode="busy")
    api_client.add_mock_server(s_idle, name="BadgeIdle")
    api_client.add_mock_server(s_light, name="BadgeLight")
    api_client.add_mock_server(s_busy, name="BadgeBusy")
    api_client.post(
        "/api/servers",
        {
            "name": "BadgeOffline",
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
            "auth_type": "password",
            "password": "x",
        },
    )
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("空闲可抢").first.wait_for(state="visible")

    colors = tracked_page.page.evaluate(
        """() => {
            const tokens = ['空闲可抢', '轻度使用', '火力全开', '离线'];
            const out = {};
            for (const t of tokens) {
                const els = Array.from(document.querySelectorAll('span, div, badge, strong')).filter(
                    el => el.children.length === 0 && (el.textContent || '').includes(t)
                );
                out[t] = els.map(el => {
                    const cs = getComputedStyle(el);
                    return { color: cs.color, bg: cs.backgroundColor };
                });
            }
            return out;
        }"""
    )
    assert colors.get("空闲可抢") and any(
        c in (entry["color"], entry["bg"])
        for entry in colors["空闲可抢"]
        for c in ("rgb(78, 159, 118)", "rgb(235, 247, 240)")
    )
    assert colors.get("轻度使用") and any(
        c in (entry["color"], entry["bg"])
        for entry in colors["轻度使用"]
        for c in ("rgb(224, 159, 62)", "rgb(253, 244, 227)")
    )
    assert colors.get("火力全开") and any(
        c in (entry["color"], entry["bg"])
        for entry in colors["火力全开"]
        for c in ("rgb(214, 90, 90)", "rgb(253, 236, 236)")
    )
    assert colors.get("离线") and any(
        c in (entry["color"], entry["bg"])
        for entry in colors["离线"]
        for c in ("rgb(154, 143, 131)", "rgb(242, 239, 234)")
    )
    tracked_page.assert_clean()


def test_E2E_T1_067_vram_capsule_progress_bar(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-bar",
                "name": "RTX 4090",
                "memory_used_mb": 12288,
                "memory_total_mb": 24576,
                "utilization_gpu": 50,
                "temperature_gpu": 55,
                "power_draw_w": 200.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="BarNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("BarNode").first.wait_for(state="visible")
    bar_info = tracked_page.page.evaluate(
        """() => {
            const bars = [
                ...document.querySelectorAll('.vram-fill, .progress-fill'),
                ...document.querySelectorAll('[style*="width"], [role="progressbar"]'),
            ];
            for (const el of bars) {
                if (el.querySelector('.vram-fill, .progress-fill, [style*="width"]')) {
                    continue;
                }
                const cs = getComputedStyle(el);
                const parent = el.parentElement;
                if (!parent) continue;
                const pw = parent.getBoundingClientRect().width;
                const w = el.getBoundingClientRect().width;
                const br = parseFloat(cs.borderTopLeftRadius || '0');
                if (pw > 40 && w > 0 && w <= pw && br >= 6) {
                    return { ratio: w / pw, br };
                }
            }
            return null;
        }"""
    )
    assert bar_info is not None
    assert bar_info["br"] >= 6.0
    assert 0.40 <= bar_info["ratio"] <= 0.60
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #14: Six Caps + Offline .woff2 Fallback (E2E-T1-068..072)
# ---------------------------------------------------------------------------


def test_E2E_T1_068_local_woff2_and_font_face_in_css(require_app: Path) -> None:
    woff2 = list((require_app / "web" / "fonts").glob("*.woff2"))
    assert woff2
    css = (require_app / "web" / "style.css").read_text(encoding="utf-8")
    assert "@font-face" in css
    assert "Six Caps" in css
    assert ".woff2" in css


def test_E2E_T1_069_brand_title_uses_six_caps(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    font_family = tracked_page.page.get_by_text("GPU VIEWER").first.evaluate(
        "el => getComputedStyle(el).fontFamily"
    )
    assert "Six Caps" in font_family
    tracked_page.assert_clean()


def test_E2E_T1_070_metrics_and_badges_use_six_caps(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="SixCapsNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("GPU 0").first.wait_for(state="visible")
    families = tracked_page.page.evaluate(
        """() => {
            const matchText = ['GPU 0', 'IDLE'];
            const found = {};
            for (const t of matchText) {
                const el = Array.from(document.querySelectorAll('*')).find(
                    e => e.children.length === 0 && (e.textContent || '').trim().includes(t)
                );
                if (el) found[t] = getComputedStyle(el).fontFamily;
            }
            return found;
        }"""
    )
    assert "Six Caps" in families.get("GPU 0", "")
    assert "Six Caps" in families.get("IDLE", "")
    tracked_page.assert_clean()


def test_E2E_T1_071_document_fonts_check_six_caps_loaded(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    loaded = tracked_page.page.evaluate(
        "async () => { await document.fonts.ready; return document.fonts.check('16px \"Six Caps\"'); }"
    )
    assert loaded is True
    tracked_page.assert_clean()


def test_E2E_T1_072_process_command_monospace_and_chinese_sans(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="FontCheck")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("python train.py --epochs 100").first.wait_for(
        state="visible"
    )
    cmd_font = tracked_page.page.get_by_text("python train.py --epochs 100").first.evaluate(
        "el => getComputedStyle(el).fontFamily"
    )
    body_font = tracked_page.page.evaluate("getComputedStyle(document.body).fontFamily")
    assert any(k in cmd_font.lower() for k in ("mono", "consolas", "courier", "menlo", "fira"))
    assert any(k in body_font.lower() for k in ("nunito", "pingfang", "microsoft yahei", "sans-serif"))
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #15: 头像.jpg Navbar Mascot & Cluster Mood (E2E-T1-073..077)
# ---------------------------------------------------------------------------


def test_E2E_T1_073_navbar_mascot_avatar_rendered(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    info = tracked_page.page.evaluate(
        """() => {
            const imgs = Array.from(document.querySelectorAll('img'));
            return imgs.map(img => ({
                src: img.getAttribute('src') || '',
                complete: img.complete,
                w: img.naturalWidth,
                h: img.naturalHeight,
            }));
        }"""
    )
    avatar = next(
        (
            i
            for i in info
            if "头像.jpg" in urllib.parse.unquote(i["src"])
        ),
        None,
    )
    assert avatar is not None
    assert avatar["complete"] is True
    assert avatar["w"] == 714 and avatar["h"] == 714
    tracked_page.assert_clean()


@pytest.mark.parametrize(
    ("mode", "expected_mood", "expected_emoji"),
    [
        pytest.param("idle", "idle_available", "😊", id="E2E-T1-074-mood-idle"),
        pytest.param("busy", "training", "💪", id="E2E-T1-075-mood-training"),
        pytest.param("hot", "high_temp", "🥵", id="E2E-T1-076-mood-hot"),
    ],
)
def test_E2E_T1_074_076_cluster_mood_online_states(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    mode: str,
    expected_mood: str,
    expected_emoji: str,
) -> None:
    ssh = make_mock_ssh(mode=mode)
    api_client.add_mock_server(ssh, name=f"Mood-{mode}")
    _, _, status_data = api_client.get("/api/status")
    assert status_data["summary"]["cluster_mood"] == expected_mood

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text(expected_emoji).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T1_077_cluster_mood_all_offline(
    live_app: AppRunner,
    api_client: ApiClient,
    tracked_page: TrackedPage,
) -> None:
    api_client.post(
        "/api/servers",
        {
            "name": "DownNode",
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
            "auth_type": "password",
            "password": "x",
        },
    )
    _, _, status_data = api_client.get("/api/status")
    assert status_data["summary"]["cluster_mood"] == "all_offline"
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("😴").first.wait_for(state="visible")
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #16: Server Cards & One-Click SSH Copy (E2E-T1-078..082)
# ---------------------------------------------------------------------------


def test_E2E_T1_078_server_card_overview_fields(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="Alpha GPU Box", group="☁️ AutoDL")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body = tracked_page.page.locator("body").inner_text()
    assert "Alpha GPU Box" in body
    assert "☁️ AutoDL" in body
    assert "在线" in body or "ONLINE" in body.upper()
    assert re.search(r"\d+\s*ms", body)
    tracked_page.assert_clean()


def test_E2E_T1_079_server_card_idle_total_gpu_count(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-0",
                "name": "RTX 4090",
                "memory_used_mb": 200,
                "memory_total_mb": 24576,
                "utilization_gpu": 1,
                "temperature_gpu": 35,
                "power_draw_w": 20.0,
                "power_limit_w": 450.0,
            },
            {
                "index": 1,
                "uuid": "GPU-1",
                "name": "RTX 4090",
                "memory_used_mb": 20000,
                "memory_total_mb": 24576,
                "utilization_gpu": 95,
                "temperature_gpu": 72,
                "power_draw_w": 380.0,
                "power_limit_w": 450.0,
            },
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="DualGPU")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body = tracked_page.page.locator("body").inner_text()
    assert re.search(r"1\s*/\s*2", body)
    tracked_page.assert_clean()


def test_E2E_T1_080_copy_ssh_writes_clipboard_and_shows_toast(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="CopyNode")
    tp = make_tracked_page(viewport={"width": 1440, "height": 900}, grant_clipboard=True)
    ui_goto_dashboard(tp.page, live_app.base_url)
    ui_click_server_card_button(tp.page, "CopyNode", r"复制|SSH")
    clip = tp.page.evaluate("navigator.clipboard.readText()")
    assert clip == f"ssh -p {ssh.ssh_port} root@127.0.0.1"
    tp.page.get_by_text(re.compile(r"已复制|复制成功|Copied", re.I)).first.wait_for(
        state="visible", timeout=5000
    )
    tp.assert_clean()


def test_E2E_T1_081_server_card_host_strip_metrics(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "cpu_percent": 25.0,
            "memory_used_mb": 16384,
            "memory_total_mb": 65536,
            "disks": [
                {"mount": "/", "free_gb": 40.0, "total_gb": 100.0},
                {"mount": "/root/autodl-tmp", "free_gb": 120.0, "total_gb": 200.0},
            ],
        },
    )
    api_client.add_mock_server(ssh, name="HostStrip")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body = tracked_page.page.locator("body").inner_text()
    assert "CPU" in body.upper()
    assert "/root/autodl-tmp" in body
    assert "40" in body and "120" in body
    tracked_page.assert_clean()


def test_E2E_T1_082_offline_server_card_friendly_error(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle", password="correct")
    api_client.add_mock_server(ssh, name="AuthErrNode", password="wrong")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body = tracked_page.page.locator("body").inner_text()
    assert "AuthErrNode" in body
    assert "离线" in body or "OFFLINE" in body.upper()
    assert "认证" in body or "密码" in body or "失败" in body
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #17: GPU Detail & Status Classification (E2E-T1-083..087)
# ---------------------------------------------------------------------------


def test_E2E_T1_083_gpu_detail_dom_fields(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-det",
                "name": "NVIDIA GeForce RTX 4090",
                "memory_used_mb": 4096,
                "memory_total_mb": 24576,
                "utilization_gpu": 25,
                "temperature_gpu": 55,
                "power_draw_w": 120,
                "power_limit_w": 450,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="DetailNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    body = tracked_page.page.locator("body").inner_text()
    for token in ("GPU 0", "RTX 4090", "25%", "55", "120", "450"):
        assert token in body
    tracked_page.assert_clean()


@pytest.mark.parametrize(
    ("gpu_spec", "procs", "exp_status", "exp_label_substr"),
    [
        pytest.param(
            {"memory_used_mb": 400, "memory_total_mb": 10000, "utilization_gpu": 2, "temperature_gpu": 40},
            [],
            "idle",
            "空闲可抢",
            id="E2E-T1-084-status-idle",
        ),
        pytest.param(
            {"memory_used_mb": 3500, "memory_total_mb": 10000, "utilization_gpu": 40, "temperature_gpu": 58},
            [],
            "light",
            "轻度使用",
            id="E2E-T1-085-status-light",
        ),
        pytest.param(
            {"memory_used_mb": 8500, "memory_total_mb": 10000, "utilization_gpu": 95, "temperature_gpu": 72},
            [],
            "busy",
            "火力全开",
            id="E2E-T1-086-status-busy",
        ),
        pytest.param(
            {"memory_used_mb": 6000, "memory_total_mb": 10000, "utilization_gpu": 70, "temperature_gpu": 84},
            [{"gpu_uuid": "GPU-cls", "pid": 4321, "user": "hotuser", "process_name": "python", "used_memory_mb": 5900, "command": "python bake.py"}],
            "hot",
            "温度偏高",
            id="E2E-T1-087-status-hot-and-process",
        ),
    ],
)
def test_E2E_T1_084_087_gpu_status_classification(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    gpu_spec: dict[str, Any],
    procs: list[dict[str, Any]],
    exp_status: str,
    exp_label_substr: str,
) -> None:
    full_gpu = {
        "index": 0,
        "uuid": "GPU-cls",
        "name": "RTX 4090",
        "power_draw_w": 200.0,
        "power_limit_w": 450.0,
        **gpu_spec,
    }
    ssh = make_mock_ssh(gpus=[full_gpu], processes=procs)
    api_client.add_mock_server(ssh, name=f"Cls-{exp_status}")
    _, _, data = api_client.get("/api/status")
    assert data["servers"][0]["gpus"][0]["status"] == exp_status

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text(exp_label_substr).first.wait_for(state="visible")
    if procs:
        body = tracked_page.page.locator("body").inner_text()
        assert "hotuser" in body and "4321" in body and "python bake.py" in body
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #18: Filtering, Search & Auto-Refresh (E2E-T1-088..092)
# ---------------------------------------------------------------------------


def test_E2E_T1_088_group_filter_tabs(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="busy")
    api_client.add_mock_server(s1, name="CloudOne", group="☁️ AutoDL")
    api_client.add_mock_server(s2, name="ProfOne", group="🏫 老师服务器")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    tracked_page.page.get_by_role("button", name=re.compile(r"☁️\s*AutoDL")).first.click()
    tracked_page.page.get_by_text("CloudOne").first.wait_for(state="visible")
    assert tracked_page.page.get_by_text("ProfOne").count() == 0 or not tracked_page.page.get_by_text("ProfOne").first.is_visible()

    tracked_page.page.get_by_role("button", name=re.compile(r"^全部")).first.click()
    tracked_page.page.get_by_text("ProfOne").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T1_089_only_idle_toggle(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s_idle = make_mock_ssh(mode="idle")
    s_busy = make_mock_ssh(mode="busy")
    api_client.add_mock_server(s_idle, name="ServerIdleOnly")
    api_client.add_mock_server(s_busy, name="ServerBusyOnly")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    toggle = tracked_page.page.get_by_label(re.compile(r"仅看有空闲卡"))
    if toggle.count() > 0:
        toggle.first.click()
    else:
        tracked_page.page.get_by_role("button", name=re.compile(r"仅看有空闲卡")).first.click()

    tracked_page.page.get_by_text("ServerIdleOnly").first.wait_for(state="visible")
    assert (
        tracked_page.page.get_by_text("ServerBusyOnly").count() == 0
        or not tracked_page.page.get_by_text("ServerBusyOnly").first.is_visible()
    )
    tracked_page.assert_clean()


def test_E2E_T1_090_keyword_search_model_user_command(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s1 = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-a100",
                "name": "NVIDIA A100-SXM4-80GB",
                "memory_used_mb": 10000,
                "memory_total_mb": 81920,
                "utilization_gpu": 50,
                "temperature_gpu": 55,
                "power_draw_w": 200.0,
                "power_limit_w": 400.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-a100",
                "pid": 111,
                "user": "alice",
                "process_name": "python",
                "used_memory_mb": 9000,
                "command": "python train_bert.py",
            }
        ],
    )
    s2 = make_mock_ssh(mode="light")  # user bob, eval.py
    api_client.add_mock_server(s1, name="SearchNodeA")
    api_client.add_mock_server(s2, name="SearchNodeB")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    search_box = tracked_page.page.locator("input[type='search'], input[placeholder*='搜索']").first
    for term, vis, hid in [
        ("A100", "SearchNodeA", "SearchNodeB"),
        ("alice", "SearchNodeA", "SearchNodeB"),
        ("eval.py", "SearchNodeB", "SearchNodeA"),
    ]:
        search_box.fill(term)
        tracked_page.page.get_by_text(vis).first.wait_for(state="visible")
        assert (
            tracked_page.page.get_by_text(hid).count() == 0
            or not tracked_page.page.get_by_text(hid).first.is_visible()
        )
    tracked_page.assert_clean()


def test_E2E_T1_091_refresh_interval_selector_and_5s_poll(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="CadenceNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    sel = tracked_page.page.locator("select").filter(has=tracked_page.page.locator("option[value='5']")).first
    opt_vals = sel.evaluate("el => Array.from(el.options).map(o => o.value)")
    assert {"5", "10", "30", "0"}.issubset(set(opt_vals))

    polls_before = ssh.stats()["poll_count"]
    sel.select_option("5")
    deadline = time.monotonic() + 7.5
    while time.monotonic() < deadline:
        if ssh.stats()["poll_count"] > polls_before:
            break
        tracked_page.page.wait_for_timeout(200)
    assert ssh.stats()["poll_count"] > polls_before
    tracked_page.assert_clean()


def test_E2E_T1_092_pause_and_immediate_refresh(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="ManualNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    sel = tracked_page.page.locator("select").filter(has=tracked_page.page.locator("option[value='5']")).first
    sel.select_option("5")
    tracked_page.page.get_by_role("button", name=re.compile(r"暂停")).first.click()
    polls_at_pause = ssh.stats()["poll_count"]
    tracked_page.page.wait_for_timeout(5600)
    assert ssh.stats()["poll_count"] == polls_at_pause

    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=10000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    assert ssh.stats()["poll_count"] > polls_at_pause
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #19: Custom Idle Thresholds (E2E-T1-093..097)
# ---------------------------------------------------------------------------


def test_E2E_T1_093_default_settings_values(api_client: ApiClient) -> None:
    st, _, data = api_client.get("/api/settings")
    assert st == 200
    s = data["settings"]
    assert s["idle_vram_percent"] == 10
    assert s["idle_util_percent"] == 10
    assert s["high_temp_c"] == 80
    assert s["busy_threshold_percent"] == 80


def test_E2E_T1_094_custom_idle_thresholds_reclassify(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-t",
                "name": "RTX 4090",
                "memory_used_mb": 2000,
                "memory_total_mb": 10000,
                "utilization_gpu": 15,
                "temperature_gpu": 50,
                "power_draw_w": 100.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["gpus"][0]["status"] == "light"

    api_client.put(
        "/api/settings", {"idle_vram_percent": 30, "idle_util_percent": 25}
    )
    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["gpus"][0]["status"] == "idle"
    assert d2["servers"][0]["idle_gpus"] == 1


def test_E2E_T1_095_custom_high_temp_and_busy_thresholds(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-hb",
                "name": "RTX 4090",
                "memory_used_mb": 3000,
                "memory_total_mb": 10000,
                "utilization_gpu": 65,
                "temperature_gpu": 76,
                "power_draw_w": 220.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh)
    api_client.put(
        "/api/settings", {"high_temp_c": 75, "busy_threshold_percent": 60}
    )
    _, _, d_hot = api_client.get("/api/status")
    assert d_hot["servers"][0]["gpus"][0]["status"] == "hot"

    api_client.put("/api/settings", {"high_temp_c": 85})
    _, _, d_busy = api_client.get("/api/status")
    assert d_busy["servers"][0]["gpus"][0]["status"] == "busy"


def test_E2E_T1_096_ui_settings_modal_updates_and_reclassifies(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-ui-th",
                "name": "RTX 4090",
                "memory_used_mb": 2500,
                "memory_total_mb": 10000,
                "utilization_gpu": 5,
                "temperature_gpu": 45,
                "power_draw_w": 90.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="ThresholdUI")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("轻度使用").first.wait_for(state="visible")

    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(tracked_page.page, idle_vram_percent=40)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible", timeout=5000)
    tracked_page.assert_clean()


def test_E2E_T1_097_ui_settings_persist_across_restart_and_reload(
    make_app: Callable[..., AppRunner],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    cfg = tmp_path / "ui_settings_persist.json"
    r1 = make_app(config_path=cfg)
    ui_goto_dashboard(tracked_page.page, r1.base_url)
    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(tracked_page.page, idle_vram_percent=35)
    r1.stop()

    r2 = make_app(config_path=cfg)
    _, _, d = ApiClient(r2.base_url).get("/api/settings")
    assert d["settings"]["idle_vram_percent"] == 35
    ui_goto_dashboard(tracked_page.page, r2.base_url)
    ui_open_settings_modal(tracked_page.page)
    val_found = tracked_page.page.evaluate(
        "() => Array.from(document.querySelectorAll('input')).some(i => i.value === '35')"
    )
    assert val_found is True
    tracked_page.assert_clean()


# ---------------------------------------------------------------------------
# Feature #20: Idle GPU Browser Notification & Sound (E2E-T1-098..102)
# ---------------------------------------------------------------------------


def test_E2E_T1_098_alert_toggles_exist_and_clickable(
    live_app: AppRunner, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(
        tracked_page.page, notify_on_idle=True, sound_on_idle=True, save=False
    )
    tracked_page.assert_clean()


def test_E2E_T1_099_alert_toggles_persist_across_reload(
    live_app: AppRunner, api_client: ApiClient, tracked_page: TrackedPage
) -> None:
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(
        tracked_page.page, notify_on_idle=True, sound_on_idle=True, save=True
    )
    tracked_page.page.reload(wait_until="networkidle")
    _, _, s = api_client.get("/api/settings")
    assert s["settings"]["notify_on_idle"] is True
    assert s["settings"]["sound_on_idle"] is True
    tracked_page.assert_clean()


def test_E2E_T1_100_notification_fires_on_busy_to_idle(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="NotifyNode")
    api_client.put("/api/settings", {"notify_on_idle": True, "sound_on_idle": False})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("火力全开").first.wait_for(state="visible")
    assert tracked_page.page.evaluate("window.__e2eAlerts.notifications.length") == 0

    ssh.set_scenario(mode="idle")
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=10000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#serverList").get_by_text("空闲可抢").first.wait_for(
        state="visible", timeout=5000
    )
    notifs = tracked_page.page.evaluate("window.__e2eAlerts.notifications")
    assert len(notifs) == 1
    assert "idle" in json.dumps(notifs[0], ensure_ascii=False).lower() or "空闲" in json.dumps(notifs[0], ensure_ascii=False)
    tracked_page.assert_clean()


def test_E2E_T1_101_audio_chime_fires_on_busy_to_idle(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="SoundNode")
    api_client.put("/api/settings", {"notify_on_idle": False, "sound_on_idle": True})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("火力全开").first.wait_for(state="visible")
    assert tracked_page.page.evaluate("window.__e2eAlerts.audioOscillators.length") == 0

    ssh.set_scenario(mode="idle")
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=10000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#serverList").get_by_text("空闲可抢").first.wait_for(
        state="visible", timeout=5000
    )
    oscs = tracked_page.page.evaluate("window.__e2eAlerts.audioOscillators")
    assert len(oscs) >= 1 and any(o["started"] for o in oscs)
    tracked_page.assert_clean()


def test_E2E_T1_102_notification_default_permission_requests_cleanly(
    live_app: AppRunner,
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    tp = make_tracked_page(
        viewport={"width": 1440, "height": 900},
        extra_init_script="window.__e2eInitialNotificationPermission = 'default';",
    )
    ui_goto_dashboard(tp.page, live_app.base_url)
    ui_open_settings_modal(tp.page)
    ui_update_settings_modal(tp.page, notify_on_idle=True, save=True)
    reqs = tp.page.evaluate("window.__e2eAlerts.permissionRequests")
    assert reqs >= 1
    tp.assert_clean()


# ---------------------------------------------------------------------------
# Feature #21: Windows & macOS Launchers (E2E-T1-103..107)
# ---------------------------------------------------------------------------


def test_E2E_T1_103_windows_bat_checks_env_and_paramiko(require_app: Path) -> None:
    txt = (require_app / "启动_Windows.bat").read_text(encoding="utf-8")
    assert "chcp 65001" in txt
    assert 'cd /d "%~dp0"' in txt
    assert "import paramiko" in txt
    assert "pip install -r" in txt and "requirements.txt" in txt


def test_E2E_T1_104_windows_bat_launches_app_and_browser(require_app: Path) -> None:
    txt = (require_app / "启动_Windows.bat").read_text(encoding="utf-8")
    assert "app.py" in txt
    assert "http://127.0.0.1:8765" in txt


def test_E2E_T1_105_macos_command_checks_python3_and_paramiko(require_app: Path) -> None:
    txt = (require_app / "启动_macOS.command").read_text(encoding="utf-8")
    assert txt.startswith("#!/bin/bash")
    assert 'cd "$(dirname "$0")"' in txt
    assert "python3" in txt and "import paramiko" in txt
    assert "requirements.txt" in txt


def test_E2E_T1_106_macos_command_opens_browser_and_runs_app(require_app: Path) -> None:
    txt = (require_app / "启动_macOS.command").read_text(encoding="utf-8")
    assert "open " in txt and "http://127.0.0.1:8765" in txt
    assert "python3 app.py" in txt


def test_E2E_T1_107_macos_command_bash_syntax_valid(require_app: Path) -> None:
    cmd_path = require_app / "启动_macOS.command"
    txt = cmd_path.read_text(encoding="utf-8")
    assert txt.count("if ") == txt.count("fi")
    bash = shutil.which("bash")
    # Avoid invoking WSL's system32/bash.exe if WSL is unconfigured; run if Git Bash exists
    if bash and "system32" not in bash.lower():
        proc = subprocess.run(
            [bash, "-n", str(cmd_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"bash -n failed: {proc.stderr}"
