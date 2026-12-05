"""Tier 5: White-Box Adversarial Regression & Gap Hardening E2E Tests (E2E-T5-001..008)."""

from __future__ import annotations

import json
import re
import socket
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from tests.e2e.app_runner import AppRunner
from tests.e2e.conftest import (
    ApiClient,
    TrackedPage,
    ui_click_server_card_button,
    ui_fill_and_save_server_modal,
    ui_goto_dashboard,
    ui_open_add_server_modal,
    ui_open_settings_modal,
    ui_update_settings_modal,
)


def test_E2E_T5_001_bug1_modal_buttons_not_stuck_disabled_during_slow_refresh(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """BUG-1: Slow post-close refreshStatus(true) must not leave Save/Confirm buttons disabled."""
    ssh_slow = make_mock_ssh(mode="idle", exec_delay_sec=2.0)
    api_client.add_mock_server(ssh_slow, name="SlowPollNodeA")

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )

    # 1. Add Server -> closeServerModal -> immediately reopen while refreshStatus(true) is in flight
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="SlowPollNodeB",
        group="☁️ AutoDL",
        host=ssh_slow.host,
        port=ssh_slow.ssh_port,
        username="root",
        auth_type="password",
        password="autodl123",
        save=False,
    )
    tracked_page.page.locator("#saveServerBtn").click()
    tracked_page.page.locator("#serverModal").wait_for(state="hidden", timeout=5000)

    # Reopen immediately while slow polling is active
    tracked_page.page.locator("#openAddServerBtn").click()
    tracked_page.page.locator("#serverModal").wait_for(state="visible", timeout=5000)
    assert not tracked_page.page.locator("#saveServerBtn").is_disabled()
    tracked_page.page.locator("#closeServerModalBtn").click()
    tracked_page.page.locator("#serverModal").wait_for(state="hidden", timeout=5000)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )

    # 2. Save Settings -> closeSettingsModal -> immediately reopen while refreshStatus(true) is in flight
    ui_open_settings_modal(tracked_page.page)
    tracked_page.page.locator("#idleVramInput").fill("25")
    tracked_page.page.locator("#saveSettingsBtn").click()
    tracked_page.page.locator("#settingsModal").wait_for(state="hidden", timeout=5000)

    tracked_page.page.locator("#openSettingsBtn").click()
    tracked_page.page.locator("#settingsModal").wait_for(state="visible", timeout=5000)
    assert not tracked_page.page.locator("#saveSettingsBtn").is_disabled()
    tracked_page.page.locator("#closeSettingsModalBtn").click()
    tracked_page.page.locator("#settingsModal").wait_for(state="hidden", timeout=5000)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )

    # 3. Confirm Delete -> closeDeleteModal -> immediately open Delete on remaining card
    ui_click_server_card_button(tracked_page.page, "SlowPollNodeB", r"删除")
    tracked_page.page.locator("#deleteModal").wait_for(state="visible", timeout=5000)
    tracked_page.page.locator("#confirmDeleteBtn").click()
    tracked_page.page.locator("#deleteModal").wait_for(state="hidden", timeout=5000)

    ui_click_server_card_button(tracked_page.page, "SlowPollNodeA", r"删除")
    tracked_page.page.locator("#deleteModal").wait_for(state="visible", timeout=5000)
    assert not tracked_page.page.locator("#confirmDeleteBtn").is_disabled()
    tracked_page.page.locator("#cancelDeleteBtn").click()
    tracked_page.page.locator("#deleteModal").wait_for(state="hidden", timeout=5000)
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    tracked_page.assert_clean()


def test_E2E_T5_002_bug2_modal_session_guard_blocks_stale_test_and_edit_races(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """BUG-2: Stale test connection & openServerModal(id) async races cannot corrupt new/closed modal."""
    ssh_slow = make_mock_ssh(mode="idle", exec_delay_sec=1.5)
    ssh_fast = make_mock_ssh(mode="idle")

    ui_goto_dashboard(tracked_page.page, live_app.base_url)

    # Part A: Slow #testConnBtn closed and reopened before response arrives
    ui_open_add_server_modal(tracked_page.page)
    ui_fill_and_save_server_modal(
        tracked_page.page,
        name="TestRaceNode",
        host=ssh_slow.host,
        port=ssh_slow.ssh_port,
        username="root",
        auth_type="password",
        password="autodl123",
        save=False,
    )
    with tracked_page.page.expect_response(
        lambda r: "/api/servers/test" in r.url
        and r.request.method == "POST"
        and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.locator("#testConnBtn").click()
        tracked_page.page.wait_for_function(
            "() => document.getElementById('testConnBtn').disabled === true"
        )
        assert "正在测试" in tracked_page.page.locator("#testConnBtn").inner_text()

        tracked_page.page.locator("#closeServerModalBtn").click()
        tracked_page.page.locator("#serverModal").wait_for(state="hidden", timeout=5000)
        tracked_page.page.locator("#openAddServerBtn").click()
        tracked_page.page.locator("#serverModal").wait_for(state="visible", timeout=5000)
        assert not tracked_page.page.locator("#testConnBtn").is_disabled()
        assert tracked_page.page.locator("#testConnBtn").inner_text().strip() == "🔌 测试连接"

    tracked_page.page.wait_for_timeout(120)
    assert not tracked_page.page.locator("#testConnResult").is_visible()
    tracked_page.page.locator("#closeServerModalBtn").click()
    tracked_page.page.locator("#serverModal").wait_for(state="hidden", timeout=5000)

    # Part B: openServerModal(id) delayed loadServersMeta() race against switch-to-Add & Close
    api_client.add_mock_server(ssh_fast, name="RaceEditNode")
    with tracked_page.page.expect_response(
        lambda r: "/api/status" in r.url and r.status == 200,
        timeout=15000,
    ):
        tracked_page.page.locator("#refreshNowBtn").click()
    tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
        state="hidden", timeout=15000
    )
    tracked_page.page.locator("#serverList").get_by_text("RaceEditNode").first.wait_for(
        state="visible"
    )

    deferred_routes: list[Any] = []

    def _hold_get_servers(route: Any) -> None:
        if route.request.method == "GET":
            deferred_routes.append(route)
        else:
            route.continue_()

    tracked_page.page.route("**/api/servers", _hold_get_servers)
    try:
        # 1) Edit -> switch to Add while GET /api/servers is in flight
        ui_click_server_card_button(tracked_page.page, "RaceEditNode", r"编辑")
        for _ in range(50):
            if deferred_routes:
                break
            tracked_page.page.wait_for_timeout(20)
        assert len(deferred_routes) == 1

        tracked_page.page.locator("#closeServerModalBtn").click()
        tracked_page.page.locator("#openAddServerBtn").click()
        assert tracked_page.page.locator("#serverModalTitle").inner_text().strip() == "添加服务器"
        assert tracked_page.page.locator("#srvNameInput").input_value() == ""

        deferred_routes.pop(0).continue_()
        tracked_page.page.wait_for_timeout(150)
        assert tracked_page.page.locator("#serverModalTitle").inner_text().strip() == "添加服务器"
        assert tracked_page.page.locator("#srvNameInput").input_value() == ""

        # 2) Add a second node not yet in state.serversMeta -> Edit -> close while GET /api/servers is in flight
        tracked_page.page.locator("#closeServerModalBtn").click()
        api_client.add_mock_server(ssh_fast, name="RaceEditNode2")
        with tracked_page.page.expect_response(
            lambda r: "/api/status" in r.url and r.status == 200,
            timeout=15000,
        ):
            tracked_page.page.locator("#refreshNowBtn").click()
        tracked_page.page.locator("#liveIndicator.is-fetching").wait_for(
            state="hidden", timeout=15000
        )
        tracked_page.page.locator("#serverList").get_by_text("RaceEditNode2").first.wait_for(
            state="visible"
        )

        ui_click_server_card_button(tracked_page.page, "RaceEditNode2", r"编辑")
        for _ in range(50):
            if deferred_routes:
                break
            tracked_page.page.wait_for_timeout(20)
        assert len(deferred_routes) == 1

        tracked_page.page.locator("#closeServerModalBtn").click()
        tracked_page.page.locator("#serverModal").wait_for(state="hidden", timeout=5000)
        deferred_routes.pop(0).continue_()
        tracked_page.page.wait_for_timeout(150)
        assert not tracked_page.page.locator("#serverModal").is_visible()
    finally:
        tracked_page.page.unroute("**/api/servers")

    tracked_page.assert_clean()


def test_E2E_T5_003_bug3_nan_inf_nvidia_smi_renders_na_with_strict_json(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    tracked_page: TrackedPage,
) -> None:
    """BUG-3: nvidia-smi nan/inf/-inf values serialize cleanly as null and render N/A."""
    ssh = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-nan-inf",
                "name": "RTX 4090 MetricTest",
                "memory_used_mb": 1024,
                "memory_total_mb": 24576,
                "utilization_gpu": "nan",
                "temperature_gpu": "inf",
                "power_draw_w": "-inf",
                "power_limit_w": 450.0,
            }
        ],
        processes=[],
    )
    api_client.add_mock_server(ssh, name="NonFiniteCheckNode")

    status, _, raw = api_client.raw_request("GET", "/api/status")
    assert status == 200
    raw_text = raw.decode("utf-8")
    assert "NaN" not in raw_text and "Infinity" not in raw_text

    def _reject_non_standard_const(const: str) -> Any:
        raise ValueError(f"Non-standard JSON constant: {const}")

    parsed = json.loads(raw_text, parse_constant=_reject_non_standard_const)
    gpu0 = parsed["servers"][0]["gpus"][0]
    assert gpu0["utilization_gpu"] is None
    assert gpu0["temperature_gpu"] is None
    assert gpu0["power_draw_w"] is None

    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    tracked_page.page.locator("#serverList").get_by_text("NonFiniteCheckNode").first.wait_for(
        state="visible"
    )
    card_text = tracked_page.page.locator("#serverList").inner_text()
    assert "RTX 4090 MetricTest" in card_text
    assert "N/A" in card_text
    tracked_page.assert_clean()


def test_E2E_T5_004_bug4_live_ssh_tokenizer_matches_backend_shlex(
    live_app: AppRunner,
    tracked_page: TrackedPage,
) -> None:
    """BUG-4: Live-typing preview matches #parseSshBtn for empty quotes and backslash escapes."""
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    ui_open_add_server_modal(tracked_page.page)

    commands = [
        'ssh -i "" root@10.0.0.9',
        r"ssh -i ~/.ssh/id\ rsa root@10.0.0.9",
        r'ssh -i "my\"key" root@10.0.0.9',
    ]
    for cmd in commands:
        tracked_page.page.locator("#srvHostInput").fill("")
        tracked_page.page.locator("#srvPortInput").fill("")
        tracked_page.page.locator("#srvUsernameInput").fill("")
        tracked_page.page.locator("#sshPasteInput").fill(cmd)

        assert tracked_page.page.locator("#srvHostInput").input_value() == "10.0.0.9"
        assert tracked_page.page.locator("#srvPortInput").input_value() == "22"
        assert tracked_page.page.locator("#srvUsernameInput").input_value() == "root"
        fb = tracked_page.page.locator("#parseSshFeedback").inner_text()
        assert "10.0.0.9:22" in fb

        with tracked_page.page.expect_response(
            lambda r: "/api/parse-ssh" in r.url and r.status == 200,
            timeout=10000,
        ):
            tracked_page.page.locator("#parseSshBtn").click()
        assert tracked_page.page.locator("#srvHostInput").input_value() == "10.0.0.9"
        assert tracked_page.page.locator("#srvPortInput").input_value() == "22"
        assert tracked_page.page.locator("#srvUsernameInput").input_value() == "root"
        assert "解析成功：root@10.0.0.9:22" in tracked_page.page.locator(
            "#parseSshFeedback"
        ).inner_text()

    tracked_page.assert_clean()


def test_E2E_T5_005_bug5_failed_refresh_interval_put_reverts_select(
    live_app: AppRunner,
    tracked_page: TrackedPage,
) -> None:
    """BUG-5: Failed PUT /api/settings reverts #refreshIntervalSelect back to previous interval."""
    ui_goto_dashboard(tracked_page.page, live_app.base_url)
    sel = tracked_page.page.locator("#refreshIntervalSelect")
    assert sel.input_value() == "10"

    def _fail_settings_put(route: Any) -> None:
        if route.request.method == "PUT":
            route.fulfill(
                status=500,
                content_type="application/json; charset=utf-8",
                body='{"ok":false,"error":{"code":"INTERNAL_ERROR","message":"simulated failure"}}',
            )
        else:
            route.continue_()

    tracked_page.page.route("**/api/settings", _fail_settings_put)
    try:
        with tracked_page.page.expect_response(
            lambda r: "/api/settings" in r.url
            and r.request.method == "PUT"
            and r.status == 500,
            timeout=10000,
        ):
            sel.select_option("30")
        tracked_page.page.locator("#toastContainer").get_by_text(
            re.compile(r"保存刷新频率失败")
        ).first.wait_for(state="visible")
        assert sel.input_value() == "10"
    finally:
        tracked_page.page.unroute("**/api/settings")

    assert len(tracked_page.http_errors) == 1
    assert tracked_page.http_errors[0]["status"] == 500
    assert len(tracked_page.console_errors) == 1
    assert "/api/settings" in tracked_page.console_errors[0]["url"]
    tracked_page.http_errors.clear()
    tracked_page.console_errors.clear()
    tracked_page.assert_clean()


def test_E2E_T5_006_gap2_gap4_multi_server_filter_and_put_key_port_null(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
) -> None:
    """GAP-2 / GAP-4: Multi-server ?server_id=, PUT auth_type='key' without key_path, POST vs PUT port=null."""
    s1 = make_mock_ssh(mode="idle")
    s2 = make_mock_ssh(mode="busy")
    srv1 = api_client.add_mock_server(s1, name="FilterNode1")
    srv2 = api_client.add_mock_server(s2, name="FilterNode2")

    st_f, _, data_f = api_client.get(f"/api/status?server_id={srv2['id']}")
    assert st_f == 200
    assert data_f["summary"]["total_servers"] == 1
    assert [s["id"] for s in data_f["servers"]] == [srv2["id"]]

    st_miss, _, data_miss = api_client.get("/api/status?server_id=unknown_srv_id")
    assert st_miss == 404
    assert data_miss["error"]["code"] == "NOT_FOUND"

    # PUT switching auth_type="key" without key_path -> 400 and disk unchanged
    st_key, _, err_key = api_client.put(
        f"/api/servers/{srv1['id']}", {"auth_type": "key"}
    )
    assert st_key == 400
    assert err_key["error"]["code"] == "VALIDATION_ERROR"
    disk = json.loads(live_app.config_path.read_text(encoding="utf-8"))
    rec1 = next(s for s in disk["servers"] if s["id"] == srv1["id"])
    assert rec1["auth_type"] == "password"

    # POST with port: null defaults to 22; PUT with port: null -> 400
    st_post_null, _, created_null = api_client.post(
        "/api/servers",
        {
            "name": "NullPortNode",
            "host": "127.0.0.1",
            "port": None,
            "username": "root",
        },
    )
    assert st_post_null == 201
    assert created_null["server"]["port"] == 22

    st_put_null, _, err_put_null = api_client.put(
        f"/api/servers/{created_null['server']['id']}", {"port": None}
    )
    assert st_put_null == 400
    assert err_put_null["error"]["code"] == "VALIDATION_ERROR"


def _raw_socket_request(host: str, port: int, raw_bytes: bytes) -> tuple[str, str]:
    with socket.create_connection((host, port), timeout=5) as sock:
        sock.sendall(raw_bytes)
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
    resp = b"".join(chunks).decode("utf-8", errors="replace")
    hdr, _, body = resp.partition("\r\n\r\n")
    return hdr, body


def test_E2E_T5_007_gap3_raw_http_body_nan_and_path_security(
    live_app: AppRunner,
    api_client: ApiClient,
) -> None:
    """GAP-3: Chunked body, invalid UTF-8, NaN settings, and raw path traversal/protected files."""
    parsed = urllib.parse.urlparse(live_app.base_url)
    host = parsed.hostname or "127.0.0.1"
    port = int(parsed.port or 80)

    # Transfer-Encoding: chunked without Content-Length
    hdr_ch, body_ch = _raw_socket_request(
        host,
        port,
        (
            f"POST /api/parse-ssh HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Connection: keep-alive\r\n"
            f"Transfer-Encoding: chunked\r\n"
            f"\r\n1c\r\n{{\"command\": \"ssh root@h\"}}\r\n0\r\n\r\n"
        ).encode("ascii"),
    )
    assert "400 Bad Request" in hdr_ch
    assert "connection: close" in hdr_ch.lower()
    assert json.loads(body_ch)["error"]["code"] == "INVALID_JSON"

    # Invalid UTF-8 body
    hdr_utf, body_utf = _raw_socket_request(
        host,
        port,
        (
            f"POST /api/parse-ssh HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Connection: close\r\n"
            f"Content-Length: 2\r\n\r\n"
        ).encode("ascii")
        + b"\xff\xfe",
    )
    assert "400 Bad Request" in hdr_utf
    assert json.loads(body_utf)["error"]["code"] == "INVALID_JSON"

    # PUT /api/settings with NaN
    st_nan, _, data_nan = api_client.put(
        "/api/settings", raw_text='{"idle_vram_percent": NaN}'
    )
    assert st_nan == 400
    assert data_nan["error"]["code"] == "VALIDATION_ERROR"

    # Static path security & directory requests
    for forbidden_path in ("/.%2e/servers.json", "/API_CONTRACT.md"):
        hdr_f, body_f = _raw_socket_request(
            host,
            port,
            f"GET {forbidden_path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode("ascii"),
        )
        assert "403 Forbidden" in hdr_f
        assert json.loads(body_f)["error"]["code"] == "FORBIDDEN"

    st_fonts, _, data_fonts = api_client.get("/fonts/")
    assert st_fonts == 404
    assert data_fonts["error"]["code"] == "NOT_FOUND"


def test_E2E_T5_008_gap7_ui_controls_modal_stack_and_overflow_regression(
    live_app: AppRunner,
    api_client: ApiClient,
    make_mock_ssh: Callable[..., Any],
    make_tracked_page: Callable[..., TrackedPage],
) -> None:
    """GAP-7: Clear/reset/eye controls, Escape stack & backdrop close, edit hints, and 1280/375 overflow."""
    long_name = "UltraLongUnbrokenServerName_" + ("X" * 90)
    long_group = "LongGroup_" + ("G" * 45)
    long_cmd = "/opt/miniconda3/envs/llm/bin/python " + ("very_long_arg_" * 15)
    ssh_ok = make_mock_ssh(
        gpus=[
            {
                "index": 0,
                "uuid": "GPU-long",
                "name": "NVIDIA_RTX_4090_" + ("SUPER_LONG_MODEL_" * 4),
                "memory_used_mb": 12000,
                "memory_total_mb": 24576,
                "utilization_gpu": 70,
                "temperature_gpu": 62,
                "power_draw_w": 280.0,
                "power_limit_w": 450.0,
            }
        ],
        processes=[
            {
                "gpu_uuid": "GPU-long",
                "pid": 9001,
                "user": "unbroken_researcher_" + ("u" * 24),
                "process_name": "python",
                "used_memory_mb": 11500,
                "command": long_cmd,
            }
        ],
    )
    ssh_err = make_mock_ssh(
        nvidia_exit_code=1,
        nvidia_error_msg="NVIDIA_ERROR_" + ("E" * 160) + "\n",
    )

    api_client.add_mock_server(ssh_ok, name=long_name, group=long_group, password="pwd123")
    api_client.add_mock_server(ssh_err, name="ErrBannerNode", group="Lab")

    tp = make_tracked_page(viewport={"width": 1280, "height": 800})
    ui_goto_dashboard(tp.page, live_app.base_url)
    tp.page.locator("#serverList").get_by_text(long_name).first.wait_for(state="visible")

    # 1. Search + #clearSearchBtn + #emptyResetFilterBtn
    search = tp.page.locator("#searchInput")
    search.fill("NoSuchServerXYZ")
    assert tp.page.locator("#clearSearchBtn").is_visible()
    assert tp.page.locator("#emptyResetFilterBtn").is_visible()
    tp.page.locator("#clearSearchBtn").click()
    assert search.input_value() == ""
    assert not tp.page.locator("#clearSearchBtn").is_visible()
    tp.page.locator("#serverList").get_by_text(long_name).first.wait_for(state="visible")

    search.fill("NoSuchServerXYZ")
    tp.page.locator("#emptyResetFilterBtn").click()
    assert search.input_value() == ""
    tp.page.locator("#serverList").get_by_text(long_name).first.wait_for(state="visible")

    # 2. #resetSettingsDefaultBtn
    ui_open_settings_modal(tp.page)
    ui_update_settings_modal(
        tp.page,
        idle_vram_percent=55,
        idle_util_percent=65,
        busy_threshold_percent=95,
        high_temp_c=99,
        save=False,
    )
    tp.page.locator("#resetSettingsDefaultBtn").click()
    assert tp.page.locator("#idleVramInput").input_value() == "10"
    assert tp.page.locator("#idleUtilInput").input_value() == "10"
    assert tp.page.locator("#busyThresholdInput").input_value() == "80"
    assert tp.page.locator("#highTempInput").input_value() == "80"
    tp.page.locator("#closeSettingsModalBtn").click()

    # 3. Edit #passwordHint + #togglePwdVisBtn + key validation
    ui_click_server_card_button(tp.page, long_name, r"编辑")
    tp.page.locator("#serverModal").wait_for(state="visible")
    assert tp.page.locator("#passwordHint").is_visible()
    pwd_input = tp.page.locator("#srvPasswordInput")
    assert pwd_input.get_attribute("type") == "password"
    tp.page.locator("#togglePwdVisBtn").click()
    assert pwd_input.get_attribute("type") == "text"
    tp.page.locator("#togglePwdVisBtn").click()
    assert pwd_input.get_attribute("type") == "password"

    tp.page.locator("#authTabKey").click()
    tp.page.locator("#saveServerBtn").click()
    tp.page.locator("#serverFormError").wait_for(state="visible")
    assert "私钥文件路径" in tp.page.locator("#serverFormError").inner_text()

    # 4. Backdrop click close
    tp.page.locator("#serverModal").click(position={"x": 5, "y": 5})
    tp.page.locator("#serverModal").wait_for(state="hidden")

    # 5. Stacked Escape precedence: deleteModal -> settingsModal -> serverModal
    tp.page.evaluate(
        """() => {
            document.getElementById('serverModal').hidden = false;
            document.getElementById('settingsModal').hidden = false;
            document.getElementById('deleteModal').hidden = false;
        }"""
    )
    tp.page.keyboard.press("Escape")
    assert not tp.page.locator("#deleteModal").is_visible()
    assert tp.page.locator("#settingsModal").is_visible()
    assert tp.page.locator("#serverModal").is_visible()

    tp.page.keyboard.press("Escape")
    assert not tp.page.locator("#settingsModal").is_visible()
    assert tp.page.locator("#serverModal").is_visible()

    tp.page.keyboard.press("Escape")
    assert not tp.page.locator("#serverModal").is_visible()

    # 6. Overflow regression at 1280x800 and 375x812
    for width, height in ((1280, 800), (375, 812)):
        tp.page.set_viewport_size({"width": width, "height": height})
        tp.page.wait_for_timeout(80)
        overflow = tp.page.evaluate(
            "() => ({sw: document.documentElement.scrollWidth, iw: window.innerWidth})"
        )
        assert overflow["sw"] <= overflow["iw"], (
            f"Horizontal overflow at {width}x{height}: scrollWidth={overflow['sw']} > innerWidth={overflow['iw']}"
        )

    tp.assert_clean()
