"""Shared pytest fixtures, readiness gate, keygen, and Playwright Edge harness."""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa
from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from tests.e2e.app_runner import AppRunner, guard_workspace_servers_json
from tests.e2e.mock_ssh_server import MockSSHServer
from tests.e2e.runtime_bridge import resolve_edge_executable

WORKSPACE = Path(__file__).resolve().parents[2]

REQUIRED_APP_FILES = (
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
)

ALERT_INIT_SCRIPT = r"""
(() => {
  const store = {
    notifications: [],
    audioOscillators: [],
    permissionRequests: 0,
    audioCreatedCount: 0,
  };
  window.__e2eAlerts = store;

  let overridePerm = null;

  class FakeNotification {
    constructor(title, options) {
      this.title = title;
      this.options = options || {};
      store.notifications.push({
        title: String(title),
        options: JSON.parse(JSON.stringify(this.options)),
      });
    }
    close() {}
    static get permission() {
      return overridePerm !== null
        ? overridePerm
        : (window.__e2eInitialNotificationPermission || 'granted');
    }
    static set permission(val) {
      overridePerm = val;
    }
    static requestPermission(cb) {
      store.permissionRequests += 1;
      const cur = FakeNotification.permission;
      const res = cur === 'default' ? 'granted' : cur;
      overridePerm = res;
      if (typeof cb === 'function') cb(res);
      return Promise.resolve(res);
    }
  }
  try {
    Object.defineProperty(window, 'Notification', {
      configurable: true,
      writable: true,
      value: FakeNotification,
    });
  } catch (e) {
    window.Notification = FakeNotification;
  }

  class FakeAudioContext {
    constructor() {
      this.state = 'running';
      this.currentTime = 0;
      this.destination = {};
      store.audioCreatedCount += 1;
    }
    resume() {
      this.state = 'running';
      return Promise.resolve();
    }
    close() {
      this.state = 'closed';
      return Promise.resolve();
    }
    createGain() {
      return {
        gain: {
          value: 0.1,
          setValueAtTime: () => {},
          exponentialRampToValueAtTime: () => {},
          linearRampToValueAtTime: () => {},
        },
        connect: () => {},
        disconnect: () => {},
      };
    }
    createOscillator() {
      const rec = {
        type: 'sine',
        freq: 440,
        started: false,
        stopped: false,
      };
      store.audioOscillators.push(rec);
      const osc = {
        get type() { return rec.type; },
        set type(v) { rec.type = v; },
        frequency: {
          get value() { return rec.freq; },
          set value(v) { rec.freq = v; },
          setValueAtTime: (v) => { rec.freq = v; },
          exponentialRampToValueAtTime: (v) => { rec.freq = v; },
        },
        connect: () => {},
        disconnect: () => {},
        start: () => { rec.started = true; },
        stop: () => { rec.stopped = true; },
      };
      return osc;
    }
  }
  window.AudioContext = FakeAudioContext;
  window.webkitAudioContext = FakeAudioContext;
})();
"""


def inspect_app_readiness(workspace: Path = WORKSPACE) -> list[str]:
    """Return missing required deliverables for live-app E2E testing."""
    missing: list[str] = []
    for rel in REQUIRED_APP_FILES:
        if not (workspace / rel).is_file():
            missing.append(rel)
    fonts_dir = workspace / "web" / "fonts"
    woff2_files = list(fonts_dir.glob("*.woff2")) if fonts_dir.is_dir() else []
    if not woff2_files:
        missing.append("web/fonts/*.woff2")
    return missing


def enforce_app_readiness(workspace: Path = WORKSPACE) -> Path:
    """Apply the two-stage readiness gate: skip in Stage 1, fail if STRICT=1."""
    missing = inspect_app_readiness(workspace)
    if missing:
        msg = f"Live app artifacts pending (M1/M2): {missing}"
        if os.environ.get("GPU_VIEWER_REQUIRE_APP") == "1":
            pytest.fail(
                f"GPU_VIEWER_REQUIRE_APP=1 set, missing required artifacts: {missing}"
            )
        pytest.skip(msg)
    return workspace


def generate_rsa_keypair(
    directory: Path,
    name: str = "id_rsa",
    passphrase: str | None = None,
) -> tuple[Path, str]:
    """Generate an ephemeral 2048-bit RSA keypair; return (priv_path, openssh_pub)."""
    directory.mkdir(parents=True, exist_ok=True)
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    enc = (
        serialization.BestAvailableEncryption(passphrase.encode("utf-8"))
        if passphrase
        else serialization.NoEncryption()
    )
    priv_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=enc,
    )
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    )
    priv_path = directory / name
    priv_path.write_bytes(priv_bytes)
    pub_str = pub_bytes.decode("ascii")
    (directory / f"{name}.pub").write_text(pub_str + "\n", encoding="utf-8")
    return priv_path, pub_str


def generate_ed25519_keypair(
    directory: Path,
    name: str = "id_ed25519",
    passphrase: str | None = None,
) -> tuple[Path, str]:
    """Generate an ephemeral Ed25519 keypair; return (priv_path, openssh_pub)."""
    directory.mkdir(parents=True, exist_ok=True)
    private_key = ed25519.Ed25519PrivateKey.generate()
    enc = (
        serialization.BestAvailableEncryption(passphrase.encode("utf-8"))
        if passphrase
        else serialization.NoEncryption()
    )
    priv_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.OpenSSH,
        encryption_algorithm=enc,
    )
    pub_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.OpenSSH,
        format=serialization.PublicFormat.OpenSSH,
    )
    priv_path = directory / name
    priv_path.write_bytes(priv_bytes)
    pub_str = pub_bytes.decode("ascii")
    (directory / f"{name}.pub").write_text(pub_str + "\n", encoding="utf-8")
    return priv_path, pub_str


@dataclass
class TrackedPage:
    """Wraps a Playwright Page with console/network error telemetry."""

    page: Page
    context: BrowserContext
    console_errors: list[dict[str, Any]] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    request_failures: list[dict[str, Any]] = field(default_factory=list)
    http_errors: list[dict[str, Any]] = field(default_factory=list)

    def clear_errors(self) -> None:
        self.console_errors.clear()
        self.page_errors.clear()
        self.request_failures.clear()
        self.http_errors.clear()

    def assert_clean(self, ignore_favicon: bool = False) -> None:
        console = self.console_errors
        http_errs = self.http_errors
        if ignore_favicon:
            console = [
                e for e in console if "favicon.ico" not in str(e.get("url", ""))
            ]
            http_errs = [
                e for e in http_errs if "favicon.ico" not in str(e.get("url", ""))
            ]
        assert not self.page_errors, f"Uncaught page errors: {self.page_errors}"
        assert not console, f"Console errors: {console}"
        assert not self.request_failures, f"Failed requests: {self.request_failures}"
        assert not http_errs, f"HTTP >= 400 responses: {http_errs}"


def attach_page_monitors(page: Page, context: BrowserContext) -> TrackedPage:
    """Attach Playwright listeners for console errors, pageerror, and HTTP failures."""
    tracked = TrackedPage(page=page, context=context)

    def _on_console(msg: Any) -> None:
        if msg.type == "error":
            tracked.console_errors.append(
                {
                    "text": msg.text,
                    "url": (msg.location or {}).get("url", ""),
                }
            )

    def _on_pageerror(exc: Any) -> None:
        tracked.page_errors.append(str(exc))

    def _on_reqfailed(req: Any) -> None:
        tracked.request_failures.append(
            {
                "url": req.url,
                "method": req.method,
                "failure": req.failure,
            }
        )

    def _on_response(resp: Any) -> None:
        if resp.status >= 400:
            tracked.http_errors.append(
                {
                    "url": resp.url,
                    "status": resp.status,
                }
            )

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("requestfailed", _on_reqfailed)
    page.on("response", _on_response)
    return tracked


# ---------------------------------------------------------------------------
# Readiness & Workspace Isolation Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def workspace_dir() -> Path:
    return WORKSPACE


@pytest.fixture
def require_app(workspace_dir: Path) -> Path:
    """Two-stage readiness gate for all Tier 1-4 tests."""
    return enforce_app_readiness(workspace_dir)


@pytest.fixture
def make_mock_ssh() -> Iterator[Callable[..., MockSSHServer]]:
    """Factory fixture that starts MockSSHServer instances and stops them cleanly."""
    servers: list[MockSSHServer] = []

    def _factory(**initial_scenario: Any) -> MockSSHServer:
        srv = MockSSHServer(initial_scenario=initial_scenario)
        srv.start()
        servers.append(srv)
        return srv

    try:
        yield _factory
    finally:
        for srv in reversed(servers):
            srv.stop()


@pytest.fixture
def make_app(
    require_app: Path,
    tmp_path: Path,
) -> Iterator[Callable[..., AppRunner]]:
    """Factory fixture spawning isolated `app.py` instances with workspace guard."""
    runners: list[AppRunner] = []
    counter = 0

    def _factory(
        config_path: Path | None = None,
        port: int | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> AppRunner:
        nonlocal counter
        counter += 1
        cfg = config_path if config_path is not None else (tmp_path / f"servers_{counter}.json")
        runner = AppRunner(
            workspace=require_app,
            config_path=cfg,
            port=port,
            extra_env=extra_env,
        )
        runner.start()
        runners.append(runner)
        return runner

    with guard_workspace_servers_json(require_app):
        try:
            yield _factory
        finally:
            for runner in reversed(runners):
                runner.stop()


@pytest.fixture
def live_app(make_app: Callable[..., AppRunner], tmp_path: Path) -> AppRunner:
    """Convenience single live `app.py` instance with isolated `servers.json`."""
    return make_app(config_path=tmp_path / "servers.json")


# ---------------------------------------------------------------------------
# Playwright + Headless Microsoft Edge Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def playwright_instance() -> Iterator[Playwright]:
    with sync_playwright() as p:
        yield p


@pytest.fixture(scope="session")
def edge_browser(playwright_instance: Playwright) -> Iterator[Browser]:
    edge_path = resolve_edge_executable()
    browser = playwright_instance.chromium.launch(
        executable_path=edge_path,
        headless=True,
        args=["--disable-gpu", "--no-sandbox"],
    )
    try:
        yield browser
    finally:
        browser.close()


@pytest.fixture
def make_tracked_page(
    edge_browser: Browser,
) -> Iterator[Callable[..., TrackedPage]]:
    """Factory creating isolated Playwright contexts with Alert spy & monitors."""
    contexts: list[BrowserContext] = []

    def _factory(
        viewport: dict[str, int] | None = None,
        grant_clipboard: bool = False,
        offline_external: bool = False,
        inject_alert_spy: bool = True,
        extra_init_script: str | None = None,
    ) -> TrackedPage:
        ctx_kwargs: dict[str, Any] = {}
        if viewport is not None:
            ctx_kwargs["viewport"] = viewport
        if grant_clipboard:
            ctx_kwargs["permissions"] = ["clipboard-read", "clipboard-write"]
        ctx = edge_browser.new_context(**ctx_kwargs)
        contexts.append(ctx)

        if inject_alert_spy:
            ctx.add_init_script(ALERT_INIT_SCRIPT)
        if extra_init_script:
            ctx.add_init_script(extra_init_script)

        if offline_external:
            def _block_external(route: Any) -> None:
                url = route.request.url
                if url.startswith("http://127.0.0.1") or url.startswith("http://localhost") or url.startswith("data:") or url.startswith("blob:"):
                    route.continue_()
                else:
                    route.abort()

            ctx.route("**/*", _block_external)

        page = ctx.new_page()
        page.on("dialog", lambda dialog: dialog.accept())
        return attach_page_monitors(page, ctx)

    try:
        yield _factory
    finally:
        for ctx in reversed(contexts):
            try:
                ctx.close()
            except Exception:
                pass


@pytest.fixture
def tracked_page(make_tracked_page: Callable[..., TrackedPage]) -> TrackedPage:
    """Default 1440x900 Playwright Edge page with Alert spy & monitors."""
    return make_tracked_page(viewport={"width": 1440, "height": 900})


# ---------------------------------------------------------------------------
# Opaque-Box HTTP API Client & Resilient Playwright UI Helpers
# ---------------------------------------------------------------------------


class ApiClient:
    """Raw HTTP/JSON client preserving exact request paths (no URL normalization)."""

    def __init__(self, base_url: str, timeout: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        parsed = urllib.parse.urlparse(self.base_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = int(parsed.port or 80)
        self.timeout = timeout

    def raw_request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        safe_path = path if path.isascii() else urllib.parse.quote(path, safe="/?=&%:")
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(method, safe_path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, data
        finally:
            conn.close()

    def json_request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        raw_text: str | None = None,
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        headers: dict[str, str] = {}
        body: bytes | None = None
        if raw_text is not None:
            body = raw_text.encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        status, resp_headers, raw = self.raw_request(method, path, body=body, headers=headers)
        parsed = json.loads(raw.decode("utf-8")) if raw else {}
        return status, resp_headers, parsed

    def get(self, path: str) -> tuple[int, dict[str, str], dict[str, Any]]:
        return self.json_request("GET", path)

    def post(
        self, path: str, payload: Any = None, raw_text: str | None = None
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        return self.json_request("POST", path, payload=payload, raw_text=raw_text)

    def put(
        self, path: str, payload: Any = None, raw_text: str | None = None
    ) -> tuple[int, dict[str, str], dict[str, Any]]:
        return self.json_request("PUT", path, payload=payload, raw_text=raw_text)

    def delete(self, path: str) -> tuple[int, dict[str, str], dict[str, Any]]:
        return self.json_request("DELETE", path)

    def add_mock_server(
        self,
        mock_ssh: MockSSHServer,
        name: str = "AutoDL RTX 4090",
        group: str = "☁️ AutoDL",
        username: str = "root",
        auth_type: str = "password",
        password: str = "autodl123",
        key_path: str = "",
        key_passphrase: str = "",
    ) -> dict[str, Any]:
        status, _, data = self.post(
            "/api/servers",
            {
                "name": name,
                "group": group,
                "host": mock_ssh.host,
                "port": mock_ssh.ssh_port,
                "username": username,
                "auth_type": auth_type,
                "password": password,
                "key_path": key_path,
                "key_passphrase": key_passphrase,
            },
        )
        assert status == 201 and data.get("ok") is True, f"add_mock_server failed: {status} {data}"
        return data["server"]


@pytest.fixture
def api_client(live_app: AppRunner) -> ApiClient:
    return ApiClient(live_app.base_url)


def ui_goto_dashboard(page: Page, base_url: str, timeout: int = 10000) -> None:
    """Navigate to dashboard and wait until initial status render settles."""
    page.goto(base_url + "/", wait_until="domcontentloaded")
    page.get_by_text("GPU VIEWER", exact=False).first.wait_for(
        state="visible", timeout=timeout
    )
    page.wait_for_load_state("networkidle", timeout=timeout)


def _find_modal_root(page: Page) -> Any:
    """Locate the currently visible modal/dialog container."""
    dialog = page.locator("[role='dialog']:visible, dialog[open], .modal.open:visible, .modal.show:visible, .modal-backdrop:visible, .modal:visible")
    if dialog.count() > 0:
        return dialog.last
    return page


def _fill_field_in_container(
    container: Any,
    name_candidates: tuple[str, ...],
    label_regex: str,
    value: str,
) -> None:
    """Fill an input/select/textarea matching name/id/placeholder/label."""
    for name in name_candidates:
        loc = container.locator(
            f"input[name='{name}']:visible, input#{name}:visible, "
            f"textarea[name='{name}']:visible, textarea#{name}:visible"
        )
        if loc.count() > 0:
            loc.first.fill(value)
            return
    by_label = container.get_by_label(re.compile(label_regex, re.IGNORECASE))
    if by_label.count() > 0:
        by_label.first.fill(value)
        return
    by_ph = container.get_by_placeholder(re.compile(label_regex, re.IGNORECASE))
    if by_ph.count() > 0:
        by_ph.first.fill(value)
        return
    raise AssertionError(
        f"Could not find input for names={name_candidates} / label={label_regex!r}"
    )


def ui_open_add_server_modal(page: Page) -> None:
    page.get_by_role("button", name=re.compile(r"添加服务器")).first.click()
    page.wait_for_timeout(150)


def ui_fill_autodl_command(page: Page, command: str, click_parse: bool = True) -> None:
    root = _find_modal_root(page)
    _fill_field_in_container(
        root,
        ("sshCommand", "ssh_command", "autodlCommand", "autodl_command", "parseCommand"),
        r"AutoDL|SSH\s*命令|ssh\s*-p|粘贴",
        command,
    )
    if click_parse:
        parse_btn = root.get_by_role("button", name=re.compile(r"解析|识别|填入"))
        if parse_btn.count() > 0:
            parse_btn.first.click()
            page.wait_for_timeout(150)


def ui_fill_and_save_server_modal(
    page: Page,
    *,
    name: str | None = None,
    group: str | None = None,
    host: str | None = None,
    port: int | str | None = None,
    username: str | None = None,
    auth_type: str | None = None,
    password: str | None = None,
    key_path: str | None = None,
    key_passphrase: str | None = None,
    save: bool = True,
    expect_error: bool = False,
) -> None:
    root = _find_modal_root(page)
    if name is not None:
        _fill_field_in_container(
            root,
            ("name", "serverName", "server_name", "srvNameInput"),
            r"服务器名称|名称",
            name,
        )
    if group is not None:
        _fill_field_in_container(
            root,
            ("group", "serverGroup", "server_group", "srvGroupInput"),
            r"分组|标签",
            group,
        )
    if host is not None:
        _fill_field_in_container(
            root,
            ("host", "serverHost", "server_host", "srvHostInput"),
            r"主机|地址|IP|Host",
            host,
        )
    if port is not None:
        _fill_field_in_container(
            root,
            ("port", "serverPort", "server_port", "srvPortInput"),
            r"端口|Port",
            str(port),
        )
    if username is not None:
        _fill_field_in_container(
            root,
            ("username", "user", "serverUser", "srvUsernameInput"),
            r"用户名|User",
            username,
        )
    if auth_type is not None:
        sel = root.locator("select[name='auth_type']:visible, select#auth_type:visible, select[name='authType']:visible")
        if sel.count() > 0:
            sel.first.select_option(auth_type)
        else:
            radio = root.locator(f"input[type='radio'][value='{auth_type}']:visible")
            if radio.count() > 0:
                radio.first.check()
            else:
                btn_lbl = r"密钥|私钥" if auth_type == "key" else r"密码"
                opt = root.get_by_role("button", name=re.compile(btn_lbl))
                if opt.count() > 0:
                    opt.first.click()
                else:
                    lbl = root.get_by_label(re.compile(btn_lbl))
                    if lbl.count() > 0:
                        lbl.first.check()
        page.wait_for_timeout(100)
    if password is not None:
        _fill_field_in_container(
            root,
            ("password", "serverPassword", "srvPasswordInput"),
            r"SSH\s*密码|^密码|登录密码|Password",
            password,
        )
    if key_path is not None:
        _fill_field_in_container(
            root,
            ("key_path", "keyPath", "srvKeyPathInput"),
            r"私钥(?:文件)?路径|密钥(?:文件)?路径|Key\s*Path",
            key_path,
        )
    if key_passphrase is not None:
        _fill_field_in_container(
            root,
            ("key_passphrase", "keyPassphrase", "passphrase", "srvKeyPassphraseInput"),
            r"私钥密码|口令|Passphrase",
            key_passphrase,
        )

    if save:
        save_btn = root.get_by_role("button", name=re.compile(r"保存|确定|提交"))
        save_btn.first.click()
        page.wait_for_function(
            """() => {
                const modal = document.getElementById('serverModal');
                const err = modal
                    ? modal.querySelector('#serverFormError.is-error, .inline-feedback.is-error:not(#parseSshFeedback):not(#testConnResult)')
                    : document.querySelector('.inline-feedback.is-error');
                const errVisible = Boolean(err && !err.hidden && err.offsetParent !== null);
                const modalClosed = modal
                    ? (modal.hidden || getComputedStyle(modal).display === 'none')
                    : !document.querySelector('[role="dialog"]:not([hidden]), dialog[open], .modal.open, .modal.show');
                return modalClosed || errVisible;
            }""",
            timeout=10000,
        )
        modal_state = page.evaluate(
            """() => {
                const modal = document.getElementById('serverModal');
                const err = modal
                    ? modal.querySelector('#serverFormError.is-error, .inline-feedback.is-error:not(#parseSshFeedback):not(#testConnResult)')
                    : document.querySelector('.inline-feedback.is-error');
                const errVisible = Boolean(err && !err.hidden && err.offsetParent !== null);
                const modalClosed = modal
                    ? (modal.hidden || getComputedStyle(modal).display === 'none')
                    : !document.querySelector('[role="dialog"]:not([hidden]), dialog[open], .modal.open, .modal.show');
                return {
                    modalClosed,
                    errVisible,
                    errText: err ? (err.innerText || err.textContent || '').trim() : '',
                };
            }"""
        )
        if expect_error:
            assert modal_state["errVisible"], (
                "Expected server modal validation error, but none was visible"
            )
            return
        assert not modal_state["errVisible"], (
            f"Unexpected server modal error: {modal_state['errText']!r}"
        )
        assert modal_state["modalClosed"], "Expected server modal to close after save"
        page.wait_for_function(
            """() => {
                const btn = document.getElementById('saveServerBtn');
                return !btn || !btn.disabled;
            }""",
            timeout=15000,
        )
        page.locator("#liveIndicator.is-fetching").wait_for(
            state="hidden", timeout=15000
        )
        page.wait_for_load_state("networkidle", timeout=15000)


def ui_locate_server_card(page: Page, server_name: str) -> Any:
    """Locate the innermost visible card element representing `server_name`."""
    handle = page.evaluate_handle(
        """(targetName) => {
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            let node;
            while ((node = walker.nextNode())) {
                if (node.textContent && node.textContent.includes(targetName)) {
                    let el = node.parentElement;
                    while (el && el !== document.body) {
                        const cs = getComputedStyle(el);
                        const br = parseFloat(cs.borderTopLeftRadius || '0');
                        if (
                            el.hasAttribute('data-server-id') ||
                            el.tagName === 'ARTICLE' ||
                            (br >= 12 && (cs.backgroundColor === 'rgb(255, 253, 249)' || cs.borderTopWidth === '2px'))
                        ) {
                            return el;
                        }
                        el = el.parentElement;
                    }
                }
            }
            return null;
        }""",
        server_name,
    )
    element = handle.as_element()
    assert element is not None, f"Could not locate server card for {server_name!r}"
    return element


def ui_click_server_card_button(
    page: Page, server_name: str, button_regex: str
) -> None:
    """Click an action button inside a specific server's card."""
    card = ui_locate_server_card(page, server_name)
    clicked = page.evaluate(
        """([cardEl, pattern]) => {
            const re = new RegExp(pattern, 'i');
            const buttons = cardEl.querySelectorAll('button, [role="button"]');
            for (const btn of buttons) {
                const text = (btn.innerText || btn.textContent || '') + ' ' + (btn.getAttribute('title') || '') + ' ' + (btn.getAttribute('aria-label') || '');
                if (re.test(text)) {
                    btn.click();
                    return true;
                }
            }
            return false;
        }""",
        [card, button_regex],
    )
    assert clicked, f"Button matching {button_regex!r} not found in card for {server_name!r}"
    page.wait_for_timeout(150)


def ui_open_settings_modal(page: Page) -> None:
    page.get_by_role("button", name=re.compile(r"设置|阈值|偏好")).first.click()
    page.wait_for_timeout(150)


def ui_update_settings_modal(
    page: Page,
    *,
    idle_vram_percent: float | None = None,
    idle_util_percent: float | None = None,
    high_temp_c: float | None = None,
    busy_threshold_percent: float | None = None,
    notify_on_idle: bool | None = None,
    sound_on_idle: bool | None = None,
    save: bool = True,
    expect_error: bool = False,
) -> None:
    root = _find_modal_root(page)
    modal_edited = False
    if idle_vram_percent is not None:
        _fill_field_in_container(
            root,
            ("idle_vram_percent", "idleVramPercent", "idleVramInput"),
            r"显存.*阈值|空闲显存",
            str(idle_vram_percent),
        )
        modal_edited = True
    if idle_util_percent is not None:
        _fill_field_in_container(
            root,
            ("idle_util_percent", "idleUtilPercent", "idleUtilInput"),
            r"利用率.*阈值|空闲利用率",
            str(idle_util_percent),
        )
        modal_edited = True
    if high_temp_c is not None:
        _fill_field_in_container(
            root,
            ("high_temp_c", "highTempC", "highTempInput"),
            r"高温|温度",
            str(high_temp_c),
        )
        modal_edited = True
    if busy_threshold_percent is not None:
        _fill_field_in_container(
            root,
            ("busy_threshold_percent", "busyThresholdPercent", "busyThresholdInput"),
            r"高负载|忙碌",
            str(busy_threshold_percent),
        )
        modal_edited = True

    def _try_modal_checkbox(names: tuple[str, ...], label_re: str, state: bool) -> bool:
        for n in names:
            cb = root.locator(f"input[type='checkbox'][name='{n}']:visible, input[type='checkbox']#{n}:visible")
            if cb.count() > 0:
                if cb.first.is_checked() != state:
                    cb.first.click()
                return True
        cb_lbl = root.get_by_label(re.compile(label_re, re.IGNORECASE))
        if cb_lbl.count() > 0:
            if cb_lbl.first.is_checked() != state:
                cb_lbl.first.click()
            return True
        return False

    pending_navbar_toggles: list[tuple[str, str, bool]] = []
    if notify_on_idle is not None:
        if _try_modal_checkbox(("notify_on_idle", "notifyOnIdle"), r"桌面通知|浏览器通知|通知", notify_on_idle):
            modal_edited = True
        else:
            pending_navbar_toggles.append(("toggleNotifyBtn", r"空闲通知|通知", notify_on_idle))
    if sound_on_idle is not None:
        if _try_modal_checkbox(("sound_on_idle", "soundOnIdle"), r"提示音|声音", sound_on_idle):
            modal_edited = True
        else:
            pending_navbar_toggles.append(("toggleSoundBtn", r"提示音|声音", sound_on_idle))

    if expect_error and save and not modal_edited and pending_navbar_toggles:
        raise AssertionError(
            "expect_error=True cannot be validated when only navbar toggles (no modal fields) were updated"
        )

    if save and (modal_edited or not pending_navbar_toggles):
        root.get_by_role("button", name=re.compile(r"保存|确定|应用")).first.click()
        page.wait_for_function(
            """() => {
                const modal = document.getElementById('settingsModal');
                const err = modal
                    ? modal.querySelector('#settingsFormError.is-error, .inline-feedback.is-error')
                    : document.querySelector('.inline-feedback.is-error');
                const errVisible = Boolean(err && !err.hidden && err.offsetParent !== null);
                const modalClosed = modal
                    ? (modal.hidden || getComputedStyle(modal).display === 'none')
                    : !document.querySelector('[role="dialog"]:not([hidden]), dialog[open], .modal.open, .modal.show');
                return modalClosed || errVisible;
            }""",
            timeout=10000,
        )
        modal_state = page.evaluate(
            """() => {
                const modal = document.getElementById('settingsModal');
                const err = modal
                    ? modal.querySelector('#settingsFormError.is-error, .inline-feedback.is-error')
                    : document.querySelector('.inline-feedback.is-error');
                const errVisible = Boolean(err && !err.hidden && err.offsetParent !== null);
                const modalClosed = modal
                    ? (modal.hidden || getComputedStyle(modal).display === 'none')
                    : !document.querySelector('[role="dialog"]:not([hidden]), dialog[open], .modal.open, .modal.show');
                return {
                    modalClosed,
                    errVisible,
                    errText: err ? (err.innerText || err.textContent || '').trim() : '',
                };
            }"""
        )
        if expect_error:
            assert modal_state["errVisible"], (
                "Expected settings modal validation error, but none was visible"
            )
            return
        assert not modal_state["errVisible"], (
            f"Unexpected settings modal error: {modal_state['errText']!r}"
        )
        assert modal_state["modalClosed"], (
            "Expected settings modal to close after save"
        )
        page.wait_for_function(
            """() => {
                const btn = document.getElementById('saveSettingsBtn');
                return !btn || !btn.disabled;
            }""",
            timeout=15000,
        )
        page.locator("#liveIndicator.is-fetching").wait_for(
            state="hidden", timeout=15000
        )

    if pending_navbar_toggles:
        settings_modal = page.locator("#settingsModal")
        if settings_modal.count() > 0 and settings_modal.first.is_visible():
            err_loc = settings_modal.locator("#settingsFormError.is-error:visible")
            assert err_loc.count() == 0, "Refusing to force-close settings modal with visible error"
            close_btn = settings_modal.locator("#closeSettingsModalBtn:visible, #cancelSettingsBtn:visible")
            if close_btn.count() > 0:
                close_btn.first.click()
            else:
                page.keyboard.press("Escape")
            settings_modal.first.wait_for(state="hidden", timeout=5000)

        for btn_id, label_re, desired in pending_navbar_toggles:
            btn = page.locator(f"button#{btn_id}[aria-pressed]:visible")
            if btn.count() == 0:
                btn = page.locator("button[aria-pressed]:visible").filter(
                    has_text=re.compile(label_re, re.IGNORECASE)
                )
            assert btn.count() > 0, (
                f"Could not find alert toggle button for #{btn_id} / {label_re}"
            )
            target = btn.first
            current = (target.get_attribute("aria-pressed") or "").lower() == "true"
            if current != desired:
                with page.expect_response(
                    lambda r: "/api/settings" in r.url
                    and r.request.method == "PUT"
                    and r.status == 200,
                    timeout=10000,
                ):
                    target.click()

