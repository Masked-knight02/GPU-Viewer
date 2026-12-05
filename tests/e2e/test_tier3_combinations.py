"""Tier 3: 24 Cross-Feature Pairwise Combination E2E Tests (E2E-T3-001..024)."""

from __future__ import annotations

import concurrent.futures
import json
import re
import time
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


def test_E2E_T3_001_autodl_parse_save_plaintext_poll_group_filter(
    live_app: AppRunner,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="busy")
    api = ApiClient(live_app.base_url)
    api.add_mock_server(s2, name="OtherGroupNode", group="🏫 老师服务器")

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_autodl_command(tracked_page.page, f"ssh -p {s1.ssh_port} root@127.0.0.1")
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="AutoDL Parsed Node",
        group="☁️ AutoDL",
        password="autodl123",
    )
    disk = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert any(s.get("password") == "autodl123" for s in disk["servers"])

    tracked_page.page.get_by_role("button", name=re.compile(r"☁️\s*AutoDL")).first.click()
    tracked_page.page.get_by_text("AutoDL Parsed Node").first.wait_for(state="visible")
    assert (
        tracked_page.page.get_by_text("OtherGroupNode").count() == 0
        or not tracked_page.page.get_by_text("OtherGroupNode").first.is_visible()
    )
    tracked_page.assert_clean()


def test_E2E_T3_002_raise_thresholds_flips_status_filter_and_mood(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-t302",
                "name": "RTX 4090",
                "memory_used_mb": 2200,
                "memory_total_mb": 10000,
                "utilization_gpu": 15,
                "temperature_gpu": 50,
                "power_draw_w": 110.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="ThresholdMoodNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#clusterMoodPill").get_by_text("💪").first.wait_for(
        state="visible"
    )

    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(
        tracked_page.page, idle_vram_percent=30, idle_util_percent=25
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible")
    tracked_page.page.locator("#clusterMoodPill").get_by_text("😊").first.wait_for(
        state="visible"
    )

    toggle = tracked_page.page.get_by_label(re.compile(r"仅看有空闲卡"))
    if toggle.count() > 0:
        toggle.first.click()
    else:
        tracked_page.page.get_by_role("button", name=re.compile(r"仅看有空闲卡")).first.click()
    tracked_page.page.get_by_text("ThresholdMoodNode").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T3_003_edit_server_host_port_invalidates_pool_to_new_ssh(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    s1 = make_mock_ssh(mode="idle", password="p1")
    s2 = make_mock_ssh(
        password="p2",
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-B",
                "name": "NVIDIA H100-SXM5-80GB",
                "memory_used_mb": 1000,
                "memory_total_mb": 81920,
                "utilization_gpu": 10,
                "temperature_gpu": 45,
                "power_draw_w": 100.0,
                "power_limit_w": 700.0,
            }
        ],
        processes=[],
    )
    srv = api_client.add_mock_server(s1, name="MigrateNode", password="p1")
    _, _, d1 = api_client.get("/api/status")
    assert d1["servers"][0]["gpus"][0]["name"] == "NVIDIA GeForce RTX 4090"

    api_client.put(
        f"/api/servers/{srv['id']}",
        {"port": s2.ssh_port, "password": "p2"},
    )
    _, _, d2 = api_client.get("/api/status")
    assert d2["servers"][0]["gpus"][0]["name"] == "NVIDIA H100-SXM5-80GB"


def test_E2E_T3_004_edit_group_blank_password_keeps_auth_working(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle", password="KeepMe!Password")
    api_client.add_mock_server(
        ssh, name="KeepPwEdit", group="GroupA", password="KeepMe!Password"
    )
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_click_server_card_button(tracked_page.page, "KeepPwEdit", r"编辑")
    ui_fill_and_save_server_modal(tracked_page.page, group="GroupB", password="")

    disk = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert disk["servers"][0]["password"] == "KeepMe!Password"
    _, _, st = api_client.get("/api/status")
    assert st["servers"][0]["online"] is True
    tracked_page.assert_clean()


def test_E2E_T3_005_delete_active_polled_server_updates_summary_and_pool(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="DelActiveNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("DelActiveNode").first.wait_for(state="visible")

    ui_click_server_card_button(tracked_page.page, "DelActiveNode", r"删除")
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
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    tracked_page.page.locator("#emptyState").wait_for(state="visible", timeout=10000)

    _, _, status_data = api_client.get("/api/status")
    assert status_data["summary"]["total_servers"] == 0
    disk = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    assert disk["servers"] == []
    tracked_page.assert_clean()


def test_E2E_T3_006_transition_only_alert_across_4_polls(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="AlertTransition")
    api_client.put("/api/settings", {"notify_on_idle": True, "sound_on_idle": True})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="火力全开"
    ).first.wait_for(state="visible")

    ssh.set_scenario(mode="idle")
    for poll_idx in range(3):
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
            assert [o["freq"] for o in alerts_1["audioOscillators"]] == [523.25, 659.25]
            assert all(
                o["started"] and o["stopped"] for o in alerts_1["audioOscillators"]
            )

    alerts = tracked_page.page.evaluate("window.__e2eAlerts")
    assert len(alerts["notifications"]) == 1
    assert len(alerts["audioOscillators"]) == 2
    assert [o["freq"] for o in alerts["audioOscillators"]] == [523.25, 659.25]
    assert all(o["started"] and o["stopped"] for o in alerts["audioOscillators"])
    tracked_page.assert_clean()


def test_E2E_T3_007_alert_rearms_after_busy_poll(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="RearmNode")
    api_client.put("/api/settings", {"notify_on_idle": True, "sound_on_idle": True})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="火力全开"
    ).first.wait_for(state="visible")

    for mode, badge in (("idle", "空闲可抢"), ("busy", "火力全开"), ("idle", "空闲可抢")):
        ssh.set_scenario(mode=mode)
        with tracked_page.page.expect_response(
            lambda r: "/api/status" in r.url and r.status == 200,
            timeout=15000,
        ):
            tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
        tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
            state="hidden", timeout=10000
        )
        tracked_page.page.locator("#serverList .gpu-status-cn").filter(
            has_text=badge
        ).first.wait_for(state="visible", timeout=5000)

    alerts = tracked_page.page.evaluate("window.__e2eAlerts")
    assert len(alerts["notifications"]) == 2
    assert len(alerts["audioOscillators"]) == 4
    assert all(o["started"] and o["stopped"] for o in alerts["audioOscillators"])
    tracked_page.assert_clean()


def test_E2E_T3_008_pause_prevents_updates_until_manual_refresh(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        mode="busy",
        host_metrics={"memory_used_mb": 16384, "memory_total_mb": 65536},
    )
    api_client.add_mock_server(ssh, name="PauseOverride")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="火力全开"
    ).first.wait_for(state="visible")

    sel = tracked_page.page.locator("select").filter(has=tracked_page.page.locator("option[value='5']")).first
    with tracked_page.page.expect_response(
        lambda r: "/api/settings" in r.url
        and r.request.method == "PUT"
        and r.status == 200,
        timeout=10000,
    ):
        sel.select_option("5")
    tracked_page.page.get_by_role("button", name=re.compile(r"暂停")).first.click()

    ssh.set_scenario(
        mode="idle",
        host_metrics={"memory_used_mb": 8192, "memory_total_mb": 65536},
    )
    tracked_page.page.wait_for_timeout(5800)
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
    ).first.wait_for(state="visible", timeout=5000)
    tracked_page.assert_clean()


def test_E2E_T3_009_combined_group_only_idle_and_keyword_filters(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="busy")
    s3 = make_mock_ssh(mode="idle")
    s4 = make_mock_ssh(mode="busy")
    api_client.add_mock_server(s1, name="AlphaTarget", group="Group1")
    api_client.add_mock_server(s2, name="AlphaBusy", group="Group1")
    api_client.add_mock_server(s3, name="AlphaOther", group="Group2")
    api_client.add_mock_server(s4, name="BetaBusy", group="Group1")

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_role("button", name=re.compile(r"Group1")).first.click()
    toggle = tracked_page.page.get_by_label(re.compile(r"仅看有空闲卡"))
    if toggle.count() > 0:
        toggle.first.click()
    else:
        tracked_page.page.get_by_role("button", name=re.compile(r"仅看有空闲卡")).first.click()
    search_box = tracked_page.page.locator("input[type='search'], input[placeholder*='搜索']").first
    search_box.fill("Alpha")

    tracked_page.page.get_by_text("AlphaTarget").first.wait_for(state="visible")
    for hidden_name in ("AlphaBusy", "AlphaOther", "BetaBusy"):
        assert (
            tracked_page.page.get_by_text(hidden_name).count() == 0
            or not tracked_page.page.get_by_text(hidden_name).first.is_visible()
        )
    tracked_page.assert_clean()


def test_E2E_T3_010_mixed_auth_and_offline_node_mood(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
    tmp_path: Path,
) -> None:
    priv, pub = generate_rsa_keypair(tmp_path, "t3_rsa")
    s_pw = make_mock_ssh(mode="idle")
    s_key = make_mock_ssh(mode="busy")
    s_key.add_authorized_key(pub, username="root")
    api_client.add_mock_server(s_pw, name="PwOnline", password="autodl123")
    api_client.add_mock_server(s_key, name="KeyOnline", auth_type="key", password="", key_path=str(priv))
    api_client.post(
        "/api/servers",
        {
            "name": "OfflinePeer",
            "host": "127.0.0.1",
            "port": allocate_free_port("127.0.0.1"),
            "username": "root",
        },
    )
    _, _, status_data = api_client.get("/api/status")
    assert status_data["summary"]["online_servers"] == 2
    assert status_data["summary"]["offline_servers"] == 1
    assert status_data["summary"]["cluster_mood"] == "idle_available"

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.get_by_text("OfflinePeer").first.wait_for(state="visible")
    tracked_page.page.get_by_text("😊").first.wait_for(state="visible")
    tracked_page.assert_clean()


def test_E2E_T3_011_search_by_process_user_then_command(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s_a = make_mock_ssh(mode="busy")   # alice, train.py
    s_b = make_mock_ssh(mode="light")  # bob, eval.py
    api_client.add_mock_server(s_a, name="ProcNodeA")
    api_client.add_mock_server(s_b, name="ProcNodeB")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    box = tracked_page.page.locator("input[type='search'], input[placeholder*='搜索']").first
    box.fill("alice")
    tracked_page.page.get_by_text("ProcNodeA").first.wait_for(state="visible")
    assert (
        tracked_page.page.get_by_text("ProcNodeB").count() == 0
        or not tracked_page.page.get_by_text("ProcNodeB").first.is_visible()
    )

    box.fill("eval.py")
    tracked_page.page.get_by_text("ProcNodeB").first.wait_for(state="visible")
    assert (
        tracked_page.page.get_by_text("ProcNodeA").count() == 0
        or not tracked_page.page.get_by_text("ProcNodeA").first.is_visible()
    )
    tracked_page.assert_clean()


def test_E2E_T3_012_lower_high_temp_flips_gpu_and_mascot_to_hot(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-76",
                "name": "RTX 4090",
                "memory_used_mb": 4000,
                "memory_total_mb": 10000,
                "utilization_gpu": 50,
                "temperature_gpu": 76,
                "power_draw_w": 220.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="TempFlipNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="轻度使用"
    ).first.wait_for(state="visible")

    ui_open_settings_modal(tracked_page.page)
    ui_update_settings_modal(tracked_page.page, high_temp_c=75)
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="温度偏高"
    ).first.wait_for(state="visible")
    tracked_page.page.locator("#clusterMoodPill").get_by_text("🥵").first.wait_for(
        state="visible"
    )
    tracked_page.assert_clean()


def test_E2E_T3_013_cluster_mood_offline_recovery_cycle(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="idle")
    api_client.add_mock_server(s1, name="Rec1")
    api_client.add_mock_server(s2, name="Rec2")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#clusterMoodPill").get_by_text("😊").first.wait_for(
        state="visible"
    )

    s1.set_scenario(drop_banner=True)
    s2.set_scenario(drop_banner=True)
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tracked_page.page.locator("#clusterMoodPill").get_by_text("😴").first.wait_for(
        state="visible"
    )

    s1.set_scenario(drop_banner=False)
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.get_by_role("button", name=re.compile(r"立即刷新")).first.click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tracked_page.page.locator("#clusterMoodPill").get_by_text("😊").first.wait_for(
        state="visible"
    )
    tracked_page.assert_clean()


def test_E2E_T3_014_test_connection_then_save_renders_2_gpus(
    live_app: AppRunner,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    gpus = [
        {
            "index": i,
            "uuid": f"GPU-d{i}",
            "name": "RTX 4090",
            "memory_used_mb": 500,
            "memory_total_mb": 24576,
            "utilization_gpu": 2,
            "temperature_gpu": 36,
            "power_draw_w": 25.0,
            "power_limit_w": 450.0,
        }
        for i in range(2)
    ]
    ssh = make_mock_ssh(gpus=gpus, processes=[])
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="TwoGPUNode",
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
    tracked_page.page.locator("#testConnResult.is-success").filter(
        has_text=re.compile(r"2\s*张\s*GPU|连接成功")
    ).first.wait_for(state="visible", timeout=10000)
    tracked_page.page.get_by_role("button", name=re.compile(r"保存|确定|提交")).first.click()
    tracked_page.page.locator("#serverModal").wait_for(state="hidden", timeout=10000)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    tracked_page.page.locator("#serverList").get_by_text("GPU 1").first.wait_for(
        state="visible", timeout=10000
    )
    tracked_page.assert_clean()


def test_E2E_T3_015_auto_refresh_5s_reuses_single_ssh_auth(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="AutoReuse")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    sel = tracked_page.page.locator("select").filter(has=tracked_page.page.locator("option[value='5']")).first
    with tracked_page.page.expect_response(
        lambda r: "/api/settings" in r.url
        and r.request.method == "PUT"
        and r.status == 200,
        timeout=10000,
    ):
        sel.select_option("5")
    deadline = time.monotonic() + 12.5
    while time.monotonic() < deadline:
        if ssh.stats()["poll_count"] >= 3:
            break
        tracked_page.page.wait_for_timeout(250)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    stats = ssh.stats()
    assert stats["poll_count"] >= 3
    assert stats["auth_count"] == 1
    tracked_page.assert_clean()


def test_E2E_T3_016_dropped_socket_reconnects_while_peer_uninterrupted(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="busy")
    api_client.add_mock_server(s1, name="DropNode")
    api_client.add_mock_server(s2, name="SteadyNode")

    api_client.get("/api/status")
    s2_auth_before = s2.stats()["auth_count"]

    s1.drop_connections()
    time.sleep(0.1)
    _, _, data = api_client.get("/api/status")
    by_name = {s["name"]: s for s in data["servers"]}
    assert by_name["DropNode"]["online"] is True
    assert by_name["SteadyNode"]["online"] is True
    assert s2.stats()["auth_count"] == s2_auth_before


def test_E2E_T3_017_autodl_create_then_copy_ssh_clipboard(
    live_app: AppRunner,
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    tp = make_tracked_page(viewport={"width": 1440, "height": 900}, grant_clipboard=True)
    ui_goto_dashboard(tp.page, live_app.base_url)
    ui_open_add_server_modal(tp.page)
    ui_fill_autodl_command(tp.page, "ssh -p 38123 root@autodl.test")
    ui_fill_and_save_server_modal(tp.page, name="ClipAutoDL", password="pw")
    tp.page.get_by_text("ClipAutoDL").first.wait_for(state="visible")
    ui_click_server_card_button(tp.page, "ClipAutoDL", r"复制|SSH")
    assert tp.page.evaluate("navigator.clipboard.readText()") == "ssh -p 38123 root@autodl.test"
    tp.assert_clean()


def test_E2E_T3_018_custom_thresholds_persisted_and_enforced_after_restart(
    make_app: Callable[..., AppRunner],
    make_mock_ssh: Callable[..., Any],
    tmp_path: Path,
) -> None:
    cfg = tmp_path / "t3_restart.json"
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-318",
                "name": "RTX 4090",
                "memory_used_mb": 2500,
                "memory_total_mb": 10000,
                "utilization_gpu": 20,
                "temperature_gpu": 45,
                "power_draw_w": 90.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    r1 = make_app(config_path=cfg)
    api1 = ApiClient(r1.base_url)
    api1.add_mock_server(ssh)
    api1.put("/api/settings", {"idle_vram_percent": 30, "idle_util_percent": 25})
    r1.stop()

    r2 = make_app(config_path=cfg)
    _, _, data = ApiClient(r2.base_url).get("/api/status")
    assert data["servers"][0]["gpus"][0]["status"] == "idle"


def test_E2E_T3_019_manual_refresh_mode_fires_zero_background_polls(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="idle")
    api_client.add_mock_server(ssh, name="ManualModeNode")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    sel = tracked_page.page.locator("select").filter(has=tracked_page.page.locator("option[value='0']")).first
    with tracked_page.page.expect_response(
        lambda r: "/api/settings" in r.url
        and r.request.method == "PUT"
        and r.status == 200,
        timeout=10000,
    ):
        sel.select_option("5")
    with tracked_page.page.expect_response(
        lambda r: "/api/settings" in r.url
        and r.request.method == "PUT"
        and r.status == 200,
        timeout=10000,
    ):
        sel.select_option("0")
    polls = ssh.stats()["poll_count"]
    tracked_page.page.wait_for_timeout(6500)
    assert ssh.stats()["poll_count"] == polls
    tracked_page.assert_clean()


def test_E2E_T3_020_idle_gpu_alongside_95_percent_autodl_disk(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(
        mode="idle",
        host_metrics={
            "disks": [
                {"mount": "/", "free_gb": 50.0, "total_gb": 100.0},
                {"mount": "/root/autodl-tmp", "free_gb": 10.0, "total_gb": 200.0},
            ]
        },
    )
    api_client.add_mock_server(ssh, name="FullDiskIdleGPU")
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=10000
    )
    tracked_page.page.locator("#serverList .gpu-status-cn").filter(
        has_text="空闲可抢"
    ).first.wait_for(state="visible")
    body = tracked_page.page.locator("body").inner_text()
    assert "/root/autodl-tmp" in body and "95" in body
    tracked_page.assert_clean()


def test_E2E_T3_021_encrypted_key_passphrase_reloaded_after_restart(
    make_app: Callable[..., AppRunner],
    make_mock_ssh: Callable[..., Any],
    tmp_path: Path,
) -> None:
    priv, pub = generate_ed25519_keypair(tmp_path, "t3_ed", passphrase="reloaded-secret")
    ssh = make_mock_ssh(mode="idle")
    ssh.add_authorized_key(pub, username="root")
    cfg = tmp_path / "t3_key_restart.json"

    r1 = make_app(config_path=cfg)
    ApiClient(r1.base_url).add_mock_server(
        ssh, auth_type="key", password="", key_path=str(priv), key_passphrase="reloaded-secret"
    )
    r1.stop()

    r2 = make_app(config_path=cfg)
    _, _, data = ApiClient(r2.base_url).get("/api/status")
    assert data["servers"][0]["online"] is True


def test_E2E_T3_022_offline_browser_with_repo_artifacts_valid(
    live_app: AppRunner,
    require_app: Path,
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    tp = make_tracked_page(viewport={"width": 1440, "height": 900}, offline_external=True)
    ui_goto_dashboard(tp.page, live_app.base_url)
    loaded = tp.page.evaluate(
        "async () => { await document.fonts.ready; return document.fonts.check('16px \"Six Caps\"'); }"
    )
    assert loaded is True
    assert "servers.json" in (require_app / ".gitignore").read_text(encoding="utf-8")
    assert b"\r" not in (require_app / "启动_macOS.command").read_bytes()
    tp.assert_clean()


def test_E2E_T3_023_parallel_status_put_delete_no_500_or_deadlock(
    api_client: ApiClient, make_mock_ssh: Callable[..., Any]
) -> None:
    s1 = make_mock_ssh(mode="idle", exec_delay_sec=0.1)
    s2 = make_mock_ssh(mode="busy", exec_delay_sec=0.1)
    srv1 = api_client.add_mock_server(s1, name="Conc1")
    srv2 = api_client.add_mock_server(s2, name="Conc2")

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        f_stat = pool.submit(lambda: ApiClient(api_client.base_url).get("/api/status")[0])
        f_put = pool.submit(lambda: ApiClient(api_client.base_url).put(f"/api/servers/{srv1['id']}", {"name": "Conc1-Updated"})[0])
        f_del = pool.submit(lambda: ApiClient(api_client.base_url).delete(f"/api/servers/{srv2['id']}")[0])
        f_stat2 = pool.submit(lambda: ApiClient(api_client.base_url).get("/api/status")[0])
        codes = [f_stat.result(), f_put.result(), f_del.result(), f_stat2.result()]
    assert all(c in (200, 404) for c in codes)


def test_E2E_T3_024_alerts_off_updates_badge_with_zero_notifications(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    ssh = make_mock_ssh(mode="busy")
    api_client.add_mock_server(ssh, name="SilentFlip")
    api_client.put("/api/settings", {"notify_on_idle": False, "sound_on_idle": False})
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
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
    tracked_page.page.locator("#serverList .gpu-stamp").filter(
        has_text="IDLE"
    ).first.wait_for(state="visible", timeout=5000)
    alerts = tracked_page.page.evaluate("window.__e2eAlerts")
    assert alerts["notifications"] == []
    assert alerts["audioOscillators"] == []
    tracked_page.assert_clean()
