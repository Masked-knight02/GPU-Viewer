"""Tier 4: 12 Real-World Playwright Headless Edge E2E Scenarios (E2E-T4-001..012)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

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


def test_E2E_T4_001_first_time_autodl_onboarding(
    make_app: Callable[..., AppRunner],
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    """First-time AutoDL onboarding from absent servers.json to live RTX 4090 card."""
    cfg = tmp_path / "onboarding_servers.json"
    assert not cfg.exists()
    runner = make_app(config_path=cfg)
    assert cfg.is_file()

    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "cpu_percent": 15.0,
            "memory_used_mb": 8192,
            "memory_total_mb": 65536,
            "disks": [
                {"mount": "/", "free_gb": 30.0, "total_gb": 50.0},
                {"mount": "/root/autodl-tmp", "free_gb": 120.0, "total_gb": 200.0},
            ],
        },
    )

    ui_goto_dashboard(tracked_page.page, runner.base_url)
    tracked_page.page.locator("#clusterMoodPill").get_by_text("😴").first.wait_for(
        state="visible"
    )

    ui_open_add_server_modal(tracked_page.page)
    ui_fill_autodl_command(tracked_page.page, f"ssh -p {ssh.ssh_port} root@127.0.0.1")
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="My First AutoDL",
        group="☁️ AutoDL",
        password="autodl123",
    )

    tracked_page.page.locator("#serverList").get_by_text("My First AutoDL").first.wait_for(
        state="visible"
    )
    tracked_page.page.locator("#serverList").get_by_text(
        "NVIDIA GeForce RTX 4090"
    ).first.wait_for(state="visible")
    tracked_page.page.locator("#serverList").get_by_text(
        "/root/autodl-tmp"
    ).first.wait_for(state="visible")
    tracked_page.page.locator("#clusterMoodPill").get_by_text("😊").first.wait_for(
        state="visible"
    )

    disk = json.loads(cfg.read_text(encoding="utf-8"))
    assert disk["servers"][0]["password"] == "autodl123"
    tracked_page.assert_clean()


def test_E2E_T4_002_multi_group_lab_cluster_monitoring(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    """Multi-group cluster: AutoDL password + Lab RSA (4xA100) + Encrypted Ed25519 (2xV100) + Offline."""
    rsa_priv, rsa_pub = generate_rsa_keypair(tmp_path, "lab_rsa")
    ed_priv, ed_pub = generate_ed25519_keypair(tmp_path, "lab_ed", passphrase="cluster-pass")

    s_autodl = make_mock_ssh(mode="busy")
    s_lab = make_mock_ssh(
        gpus=[
            {
                "index": i,
                "uuid": f"GPU-A100-{i}",
                "name": "NVIDIA A100-SXM4-80GB",
                "memory_used_mb": 1000 if i == 0 else 70000,
                "memory_total_mb": 81920,
                "utilization_gpu": 2 if i == 0 else 92,
                "temperature_gpu": 38 if i == 0 else 68,
                "power_draw_w": 75.0 if i == 0 else 350.0,
                "power_limit_w": 400.0,
            }
            for i in range(4)
        ],
        processes=[
            {
                "gpu_uuid": "GPU-A100-1",
                "pid": 5001,
                "user": "prof_chen",
                "process_name": "python",
                "used_memory_mb": 69000,
                "command": "python pretrain.py",
            }
        ],
    )
    s_lab.add_authorized_key(rsa_pub, username="root")

    s_cluster = make_mock_ssh(
        gpus=[
            {
                "index": i,
                "uuid": f"GPU-V100-{i}",
                "name": "Tesla V100-PCIE-32GB",
                "memory_used_mb": 16000,
                "memory_total_mb": 32768,
                "utilization_gpu": 60,
                "temperature_gpu": 58,
                "power_draw_w": 180.0,
                "power_limit_w": 250.0,
            }
            for i in range(2)
        ],
        processes=[],
    )
    s_cluster.add_authorized_key(ed_pub, username="cluster")

    api_client.add_mock_server(s_autodl, name="AutoDL-Node", group="☁️ AutoDL")
    api_client.add_mock_server(
        s_lab, name="Prof-A100-Node", group="🏫 老师服务器", auth_type="key", password="", key_path=str(rsa_priv)
    )
    api_client.add_mock_server(
        s_cluster,
        name="Lab-V100-Node",
        group="🖥️ 实验室集群",
        username="cluster",
        auth_type="key",
        password="",
        key_path=str(ed_priv),
        key_passphrase="cluster-pass",
    )
    api_client.post(
        "/api/servers",
        {
            "name": "Offline-Node",
            "group": "🖥️ 实验室集群",
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
        },
    )

    _, _, status_data = api_client.get("/api/status")
    assert status_data["summary"]["online_servers"] == 3
    assert status_data["summary"]["offline_servers"] == 1
    assert status_data["summary"]["total_gpus"] == 7
    assert status_data["summary"]["idle_gpus"] == 1

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    for txt in ("AutoDL-Node", "Prof-A100-Node", "Lab-V100-Node", "Offline-Node", "prof_chen"):
        tracked_page.page.get_by_text(txt).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T4_003_zero_console_error_offline_network_audit(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    """Block all external network calls; exercise dashboard, modals, filters, refresh with 0 errors."""
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="OfflineAuditNode", group="☁️ AutoDL")
    tp = make_tracked_page(viewport={"width": 1440, "height": 900}, offline_external=True)

    ui_goto_dashboard(tp.page, live_app.base_url)
    ui_open_add_server_modal(tp.page)
    tp.page.get_by_role("button", name=re.compile(r"取消|关闭|×")).first.click()
    ui_open_settings_modal(tp.page)
    tp.page.get_by_role("button", name=re.compile(r"取消|关闭|×")).first.click()
    tp.page.get_by_role("button", name=re.compile(r"☁️\s*AutoDL")).first.click()
    tp.page.locator("#groupPills").get_by_role(
        "button", name=re.compile(r"^全部")
    ).first.click()
    with tp.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tp.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tp.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tp.assert_clean()


def test_E2E_T4_004_visual_design_six_caps_avatar_and_moods_audit(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """Verify warm-bright CSS tokens, Six Caps font, 714x714 头像.jpg, and all 4 cluster moods."""
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="VisualAuditNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    audit = tracked_page.page.evaluate(
        """async () => {
            await document.fonts.ready;
            const bodyBg = getComputedStyle(document.body).backgroundColor;
            const fontLoaded = document.fonts.check('16px "Six Caps"');
            const img = Array.from(document.querySelectorAll('img')).find(
                i => decodeURIComponent(i.getAttribute('src') || '').includes('头像.jpg')
            );
            return {
                bodyBg,
                fontLoaded,
                avatarOk: Boolean(img && img.complete && img.naturalWidth === 714 && img.naturalHeight === 714),
            };
        }"""
    )
    assert audit["bodyBg"] == "rgb(250, 247, 242)"
    assert audit["fontLoaded"] is True
    assert audit["avatarOk"] is True

    tracked_page.page.locator("#clusterMoodPill").get_by_text("😊").first.wait_for(
        state="visible"
    )
    for mode, emoji in (("busy", "💪"), ("hot", "🥵"), ("drop_banner", "😴")):
        if mode == "drop_banner":
            ssh.set_scenario(drop_banner=True)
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


def test_E2E_T4_005_gpu_hunting_and_custom_threshold_tuning(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """Student lowers strictness to 40% VRAM / 30% util to hunt a lightly-used GPU."""
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-hunt",
                "name": "RTX 4090",
                "memory_used_mb": 2800,
                "memory_total_mb": 10000,
                "utilization_gpu": 15,
                "temperature_gpu": 48,
                "power_draw_w": 110.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="HuntServer")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="轻度使用"
    ).first.wait_for(state="visible")

    toggle = tracked_page.page.get_by_label(re.compile(r"仅看有空闲卡"))
    if toggle.count() > 0:
        toggle.first.click()
    else:
        tracked_page.page.get_by_role("button", name=re.compile(r"仅看有空闲卡")).first.click()
    assert (
        tracked_page.page.locator("#serverList").get_by_text("HuntServer").count() == 0
        or not tracked_page.page.locator("#serverList").get_by_text("HuntServer").first.is_visible()
    )

    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(
        tracked_page.page, idle_vram_percent=40, idle_util_percent=30
    )
    tracked_page.page.locator("#serverList").get_by_text("HuntServer").first.wait_for(
        state="visible"
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible")

    tracked_page.page.reload(wait_until="networkidle")
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    tracked_page.page.locator("#serverList").get_by_text("HuntServer").first.wait_for(
        state="visible"
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible")
    assert tracked_page.page.locator("#kpiIdleGpus").inner_text().strip() == "1"
    tracked_page.assert_clean()


def test_E2E_T4_006_whos_running_investigation_and_ssh_quick_connect(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    """Inspect untruncated username & monospace command, then copy exact SSH login command."""
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": i,
                "uuid": f"GPU-inv-{i}",
                "name": "NVIDIA A100-SXM4-80GB",
                "memory_used_mb": 40000,
                "memory_total_mb": 81920,
                "utilization_gpu": 90,
                "temperature_gpu": 70,
                "power_draw_w": 320.0,
                "power_limit_w": 400.0,
            }
            for i in range(4)
        ],
        processes=[
            {
                "gpu_uuid": "GPU-inv-2",
                "pid": 24680,
                "user": "researcher_long_name_01",
                "process_name": "python",
                "used_memory_mb": 39500,
                "command": "python train_llm.py --model llama --epochs 10",
            }
        ],
    )
    api_client.add_mock_server(ssh, name="InvestigateServer")
    tp = make_tracked_page(viewport={"width": 1440, "height": 900}, grant_clipboard=True)
    ui_goto_dashboard(tp.page, live_app.base_url)

    box = tp.page.locator("input[type='search'], input[placeholder*='搜索']").first
    box.fill("researcher_long_name_01")
    tp.page.locator("#serverList").get_by_text("researcher_long_name_01").first.wait_for(
        state="visible"
    )

    box.fill("train_llm.py")
    tp.page.locator("#serverList").get_by_text("24680").first.wait_for(state="visible")
    tp.page.locator("#serverList").get_by_text(
        "python train_llm.py --model llama --epochs 10"
    ).first.wait_for(state="visible")

    ui_click_server_card_button(tp.page, "InvestigateServer", r"复制|SSH")
    tp.page.get_by_text(re.compile(r"已复制|复制成功|Copied", re.I)).first.wait_for(
        state="visible"
    )
    assert tp.page.evaluate("navigator.clipboard.readText()") == f"ssh -p {ssh.ssh_port} root@127.0.0.1"
    tp.assert_clean()


def test_E2E_T4_007_busy_to_idle_alerting_workflow(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """Full transition-only alerting lifecycle: busy -> idle (1) -> idle (1) -> busy -> idle (2)."""
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="AlertLifecycle")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(
        tracked_page.page, notify_on_idle=True, sound_on_idle=True
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="火力全开"
    ).first.wait_for(state="visible")
    pre_alerts = tracked_page.page.evaluate("window.__e2eAlerts")
    assert len(pre_alerts["notifications"]) == 0
    assert len(pre_alerts["audioOscillators"]) == 2
    assert [o["freq"] for o in pre_alerts["audioOscillators"]] == [523.25, 659.25]
    assert all(o["started"] and o["stopped"] for o in pre_alerts["audioOscillators"])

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
    ).first.wait_for(state="visible")
    alerts_1 = tracked_page.page.evaluate("window.__e2eAlerts")
    assert len(alerts_1["notifications"]) == 1
    assert len(alerts_1["audioOscillators"]) == 4
    assert [o["freq"] for o in alerts_1["audioOscillators"][2:4]] == [523.25, 659.25]
    assert all(o["started"] and o["stopped"] for o in alerts_1["audioOscillators"])

    # Hold idle for 2 more polls -> zero spam on both channels
    for _ in range(2):
        with tracked_page.page.expect_response(
            lambda r: "/api/status" in r.url and r.status == 200,
            timeout=15000,
        ):
            tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
        tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
            state="hidden", timeout=10000
        )
    alerts_hold = tracked_page.page.evaluate("window.__e2eAlerts")
    assert len(alerts_hold["notifications"]) == 1
    assert len(alerts_hold["audioOscillators"]) == 4

    # Busy then idle again -> fires second alert
    ssh.set_scenario(mode="busy")
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="火力全开"
    ).first.wait_for(state="visible")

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
    ).first.wait_for(state="visible")
    alerts_2 = tracked_page.page.evaluate("window.__e2eAlerts")
    assert len(alerts_2["notifications"]) == 2
    assert len(alerts_2["audioOscillators"]) == 6
    assert [o["freq"] for o in alerts_2["audioOscillators"][4:6]] == [523.25, 659.25]
    assert all(o["started"] and o["stopped"] for o in alerts_2["audioOscillators"])
    tracked_page.assert_clean()


def test_E2E_T4_008_thermal_emergency_and_autodl_disk_full_triage(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """Server A hits 86°C while Server B /root/autodl-tmp is 98% full (4.0 GB free)."""
    s_hot = make_mock_ssh(mode="hot")
    s_disk = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [
                {"mount": "/", "free_gb": 40.0, "total_gb": 100.0},
                {"mount": "/root/autodl-tmp", "free_gb": 4.0, "total_gb": 200.0},
            ]
        },
    )
    api_client.add_mock_server(s_hot, name="HotServerA")
    api_client.add_mock_server(s_disk, name="DiskFullServerB")

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="温度偏高"
    ).first.wait_for(state="visible")
    tracked_page.page.locator("#clusterMoodPill").get_by_text("🥵").first.wait_for(
        state="visible"
    )
    body = tracked_page.page.locator("#serverList").inner_text()
    assert "/root/autodl-tmp" in body
    assert "98" in body or "4.0" in body or "4 GB" in body
    tracked_page.assert_clean()


def test_E2E_T4_009_full_server_lifecycle_and_restart_persistence(
    make_app: Callable[..., AppRunner],
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    """Add 2 servers via UI -> Edit 1 without touching password -> Delete 2 -> Restart -> Live poll."""
    cfg = tmp_path / "lifecycle_servers.json"
    s1 = make_mock_ssh(mode="idle", password="s1-secret-password")
    s2 = make_mock_ssh(mode="busy", password="s2-secret-password")

    r1 = make_app(config_path=cfg)
    ui_goto_dashboard(tracked_page.page, r1.base_url)

    for nm, grp, srv, pw in (
        ("ServerOne", "☁️ AutoDL", s1, "s1-secret-password"),
        ("ServerTwo", "🏫 老师服务器", s2, "s2-secret-password"),
    ):
        ui_open_add_server_modal(tracked_page.page)
        ui_fill_and_save_server_modal(
            tracked_page.page,
            name=nm,
            group=grp,
            host=srv.host,
            port=srv.ssh_port,
            username="root",
            auth_type="password",
            password=pw,
        )
        tracked_page.page.locator("#serverList").get_by_text(nm).first.wait_for(
            state="visible"
        )

    ui_click_server_card_button(tracked_page.page, "ServerOne", r"编辑")
    ui_fill_and_save_server_modal(
        tracked_page.page, name="ServerOneRenamed", group="🖥️ 实验室集群", password=""
    )
    tracked_page.page.locator("#serverList").get_by_text("ServerOneRenamed").first.wait_for(
        state="visible"
    )

    ui_click_server_card_button(tracked_page.page, "ServerTwo", r"删除")
    confirm_btn = tracked_page.page.locator("#deleteModal").get_by_role(
        "button", name=re.compile(r"确认删除|确认|确定")
    )
    confirm_btn.first.wait_for(state="visible", timeout=5000)
    with tracked_page.page.expect_response(
        lambda r: "/api/servers/" in r.url
        and r.request.method == "DELETE"
        and r.status == 200,
        timeout=10000,
    ):
        confirm_btn.first.click()
    tracked_page.page.locator("#deleteModal").wait_for(state="hidden", timeout=10000)
    tracked_page.page.locator("#serverList").get_by_text("ServerTwo").wait_for(
        state="detached", timeout=10000
    )
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    assert tracked_page.page.locator("#serverList").get_by_text("ServerTwo").count() == 0
    r1.stop()

    r2 = make_app(config_path=cfg)
    ui_goto_dashboard(tracked_page.page, r2.base_url)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    tracked_page.page.locator("#serverList").get_by_text("ServerOneRenamed").first.wait_for(
        state="visible"
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible")
    assert tracked_page.page.locator("#serverList").get_by_text("ServerTwo").count() == 0
    assert tracked_page.page.get_by_text("ServerTwo").count() == 0
    tracked_page.assert_clean()


def test_E2E_T4_010_auto_refresh_cadence_pause_and_manual_override(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """Set 5s -> observe 2 auto-polls -> Pause -> mutate mock -> wait 6.5s -> Immediate Refresh."""
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="CadenceLifecycle")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    sel = tracked_page.page.locator("select").filter(has=tracked_page.page.locator("option[value='5']")).first
    with tracked_page.page.expect_response(
        lambda r: "/api/settings" in r.url
        and r.request.method == "PUT"
        and r.status == 200,
        timeout=10000,
    ):
        sel.select_option("5")
    start_polls = ssh.stats()["poll_count"]
    deadline = time.monotonic() + 12.5
    while time.monotonic() < deadline:
        if ssh.stats()["poll_count"] >= start_polls + 2:
            break
        tracked_page.page.wait_for_timeout(250)
    assert ssh.stats()["poll_count"] >= start_polls + 2

    tracked_page.page.get_by_role("button", name=re.compile(r"暂停")).first.click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    paused_polls = ssh.stats()["poll_count"]
    ssh.set_scenario(mode="idle")
    tracked_page.page.wait_for_timeout(6500)
    assert ssh.stats()["poll_count"] == paused_polls
    assert tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="火力全开"
    ).first.is_visible()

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
    ).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T4_011_manual_servers_json_notepad_editing_workflow(
    make_app: Callable[..., AppRunner],
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    """User edits servers.json directly on disk (Notepad workflow) and reloads dashboard."""
    cfg = tmp_path / "notepad_servers.json"
    s1 = make_mock_ssh(mode="busy", password="notepad-password")
    runner = make_app(config_path=cfg)
    runner.stop()

    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["servers"].append(
        {
            "id": "notepad_srv_1",
            "name": "Notepad Added Node",
            "group": "🏫 老师服务器",
            "host": s1.host,
            "port": s1.ssh_port,
            "username": "root",
            "auth_type": "password",
            "password": "notepad-password",
            "key_path": "",
            "key_passphrase": "",
        }
    )
    cfg.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    runner2 = make_app(config_path=cfg)
    ui_goto_dashboard(tracked_page.page, runner2.base_url)
    tracked_page.page.locator("#serverList").get_by_text("Notepad Added Node").first.wait_for(
        state="visible"
    )
    tracked_page.page.locator("#serverList").get_by_text("🏫 老师服务器").first.wait_for(
        state="visible"
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="火力全开"
    ).first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T4_012_repo_packaging_and_cross_platform_launcher_audit(
    require_app: Path,
) -> None:
    """Audit packaging artifacts and Windows/macOS launcher scripts end-to-end."""
    example = json.loads(
        (require_app / "servers.example.json").read_text(encoding="utf-8")
    )
    assert len(example["servers"]) >= 2
    assert "paramiko" in (require_app / "requirements.txt").read_text(encoding="utf-8").lower()
    gitignore = (require_app / ".gitignore").read_text(encoding="utf-8")
    assert "servers.json" in gitignore and "__pycache__/" in gitignore

    win_bat = (require_app / "启动_Windows.bat").read_text(encoding="utf-8")
    assert "chcp 65001" in win_bat
    assert '"%~dp0"' in win_bat or '"%~dp0app.py"' in win_bat
    assert "import paramiko" in win_bat and "http://127.0.0.1:8765" in win_bat

    mac_bytes = (require_app / "启动_macOS.command").read_bytes()
    assert b"\r" not in mac_bytes
    mac_txt = mac_bytes.decode("utf-8")
    assert mac_txt.startswith("#!/bin/bash")
    assert '"$(dirname "$0")"' in mac_txt
    assert "import paramiko" in mac_txt and "open " in mac_txt

    bash = shutil.which("bash")
    if bash and "system32" not in bash.lower():
        proc = subprocess.run(
            [bash, "-n", str(require_app / "启动_macOS.command")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
