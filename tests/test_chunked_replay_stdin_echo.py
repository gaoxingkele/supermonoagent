"""Regression tests for >32 KiB chunked replay stdin echo and footer supplement pacing."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
import urllib.request

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from supermonoagent.history_context import unpack_history_context
from supermonoagent.protocol import (
    OP_HELLO,
    OP_HELLO_OK,
    OP_HISTORY_CONTEXT,
    OP_OUTPUT,
    OP_SUBSCRIBE,
    pack_json,
    unpack,
)
from supermonoagent.pty import WinPty
from test_client_integration import isolated_host, receive_op

FOOTER = b"\x1b7\x1b[27;1Hcontext 52% weekly 81%\x1b8"


@pytest.mark.parametrize("relay", [False, True])
def test_chunked_snapshot_runs_footer_supplement_only_once_at_commit_frame(relay):
    async def check():
        async with isolated_host() as (daemon, direct, uplink):
            window = daemon.hub.open_window("Patent chunked", owner=daemon.token)
            session = daemon.hub.open_cli(window.id, "cmd")
            payload_bytes = b"P" * (140 * 1024)
            session.pump.remember(payload_bytes)
            session.pty.footer_patch = Mock(return_value=FOOTER)

            headers = {} if relay else {"Authorization": "Bearer " + daemon.token}
            async with connect(
                uplink if relay else direct,
                additional_headers=headers,
                compression=None,
                max_size=1024 * 1024,
            ) as socket_ws:
                if relay:
                    await socket_ws.send(
                        json.dumps({"op": "phone", "code": "local-test", "token": daemon.token, "reliable": True})
                    )
                    assert json.loads(await socket_ws.recv())["op"] == "ready"
                await socket_ws.send(
                    pack_json(
                        OP_HELLO,
                        {
                            "token": daemon.token,
                            "multiplex": True,
                            "reliable": True,
                            "history_context": 1,
                            "history_resume": 1,
                            "history_chunks": 1,
                        },
                    )
                )
                await receive_op(socket_ws, OP_HELLO_OK)
                await socket_ws.send(pack_json(OP_SUBSCRIBE, {"sessions": [session.id]}))

                replayed = bytearray()
                chunk_count = 0
                footer_seen = False
                async with asyncio.timeout(4):
                    while not footer_seen:
                        raw = await socket_ws.recv()
                        if not isinstance(raw, bytes):
                            continue
                        op, pay = unpack(raw)
                        if op == OP_HISTORY_CONTEXT:
                            sid, ctx, data = unpack_history_context(pay)
                            assert sid == session.id
                            assert ctx["kind"] in ("snapshot", "resume")
                            chunk_count += 1
                            replayed.extend(data)
                        elif op == OP_OUTPUT:
                            assert pay == session.id.encode() + b"\0" + FOOTER
                            footer_seen = True

                assert chunk_count >= 5
                assert bytes(replayed) == payload_bytes
                session.pty.footer_patch.assert_called_once_with(session.cols, session.rows)

    asyncio.run(check())


def test_slow_console_snapshot_records_completion_timestamp_for_cache_ttl():
    process = Mock(pid=321)
    fake = SimpleNamespace(PtyProcess=SimpleNamespace(spawn=Mock(return_value=process)))
    identity = (654, 987654)
    # Simulate read_console taking 1.4 seconds of wall time; a concurrent caller
    # arriving 0.1s after completion (monotonic 11.5) must hit the fresh cache.
    with patch.dict(sys.modules, {"winpty": fake}), \
            patch("supermonoagent.console_snapshot._process_identity", return_value=identity), \
            patch("supermonoagent.console_snapshot.read_console", return_value={"safe": "fixture"}) as read, \
            patch("supermonoagent.console_snapshot.footer_patch", return_value=FOOTER), \
            patch("supermonoagent.pty.time.monotonic", side_effect=[10.0, 11.5, 12.6]), \
            patch("supermonoagent.pty.time.perf_counter", side_effect=[100.0, 101.4, 200.0, 200.2]):
        pty = WinPty(["fixture"], ".", cols=100, rows=28)
        assert pty.footer_patch(100, 28) == FOOTER
        assert pty.footer_patch(100, 28) == FOOTER
        assert read.call_count == 1
        assert pty.footer_patch(100, 28) == FOOTER
        assert read.call_count == 2


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _CdpPage:
    """Minimal CDP driver over websockets so real headless Edge runs without external Playwright."""

    def __init__(self, ws) -> None:
        self._ws = ws
        self._seq = 0
        self.exceptions: list[str] = []

    async def call(self, method: str, params: dict | None = None):
        self._seq += 1
        req_id = self._seq
        await self._ws.send(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await asyncio.wait_for(self._ws.recv(), 10))
            if msg.get("method") == "Runtime.exceptionThrown":
                self.exceptions.append(json.dumps(msg.get("params"), ensure_ascii=False))
                continue
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} failed: {msg['error']}")
                return msg.get("result") or {}

    async def evaluate(self, expression: str):
        res = await self.call(
            "Runtime.evaluate",
            {"expression": f"({expression})", "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    async def wait_for(self, predicate_js: str, timeout: float = 15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if await self.evaluate(f"({predicate_js})()"):
                return
            await asyncio.sleep(0.04)
        diag = await self.evaluate(
            """(() => {
                const p = window.smaWorkspace?.activePane;
                return p ? {
                    sid: p.sid, ready: p.ready, chunkedReplay: p.chunkedReplay,
                    skippingChunkedReplay: p.skippingChunkedReplay,
                    replayPending: p.replayPending, recoveryPending: p.recoveryPending,
                    deferredSnapshot: p.deferredSnapshot, writing: p.writing,
                    frames: p.frames.length, disableStdin: p.term.options.disableStdin,
                    localDraftRaw: p.localDraftRaw
                } : null;
            })()"""
        )
        raise TimeoutError(f"Timed out waiting for {predicate_js}; activePane={diag}")

    async def type_keys(self, text: str) -> None:
        for ch in text:
            await self.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": ch, "unmodifiedText": ch, "key": ch})
            await self.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": ch})


def test_background_tabs_and_scrolled_history_preserve_keyboard_echo_after_chunked_replays():
    edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    if not edge.exists():
        edge = Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe")
    if not edge.exists():
        pytest.skip("Local Edge required")
    asyncio.run(_exercise_browser_echo(edge))


async def _exercise_browser_echo(edge: Path):
    async with isolated_host() as (daemon, _direct, _relay):
        win_a = daemon.hub.open_window("专利-登康", owner=daemon.token)
        sess_a = daemon.hub.open_cli(win_a.id, "powershell")
        win_b = daemon.hub.open_window("专利-鲍鱼", owner=daemon.token)
        sess_b = daemon.hub.open_cli(win_b.id, "powershell")

        # Echo any PTY write straight back to the session output stream so
        # real keyboard echo is observable end-to-end in xterm.js.
        for sess in (sess_a, sess_b):
            orig_write = sess.pty.write

            def make_echo_write(s, base_write):
                def _write(data: bytes):
                    base_write(data)
                    s.pty.inbox.put(data)
                return _write

            sess.pty.write = make_echo_write(sess, orig_write)

        sess_a.pump.remember(b"PATENT_A_ROW_" + (b"A" * 40 + b"\r\n") * 2600)  # ~110 KiB (>32 KiB, <256 KiB)
        sess_b.pump.remember(b"PATENT_B_ROW_" + (b"B" * 40 + b"\r\n") * 2600)  # ~110 KiB (>32 KiB, <256 KiB)

        async with serve(daemon.handle_socket, "127.0.0.1", 0, process_request=daemon.serve_http) as server:
            port = server.sockets[0].getsockname()[1]
            url = f"http://127.0.0.1:{port}/workspace?direct=1&renderer=dom#token={daemon.token}"
            cdp_port = _free_tcp_port()
            with tempfile.TemporaryDirectory(prefix="sma-edge-echo-", ignore_cleanup_errors=True) as profile_dir:
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
                proc = subprocess.Popen(
                    [
                        str(edge),
                        "--headless=new",
                        "--disable-gpu",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--window-size=1180,780",
                        f"--user-data-dir={profile_dir}",
                        f"--remote-debugging-port={cdp_port}",
                        url,
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
                try:
                    ws_url = None
                    deadline = time.monotonic() + 15.0
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    while time.monotonic() < deadline:
                        try:
                            with opener.open(f"http://127.0.0.1:{cdp_port}/json/list", timeout=1) as resp:
                                targets = json.loads(resp.read().decode("utf-8"))
                            page_target = next(
                                (t for t in targets if t.get("type") == "page" and "/workspace" in t.get("url", "")),
                                None,
                            )
                            if page_target and page_target.get("webSocketDebuggerUrl"):
                                ws_url = page_target["webSocketDebuggerUrl"]
                                break
                        except OSError:
                            pass
                        await asyncio.sleep(0.1)
                    assert ws_url, "Headless Edge did not expose CDP page socket"

                    async with connect(ws_url, max_size=4 * 1024 * 1024, proxy=None) as cdp_ws:
                        page = _CdpPage(cdp_ws)
                        await page.call("Runtime.enable")
                        await page.call("Page.bringToFront")

                        pane_ready = """() => {
                            const p = window.smaWorkspace?.activePane;
                            return Boolean(p && p.ready && !p.chunkedReplay && !p.replayPending
                                && !p.writing && !p.frames.length && p.term.options.disableStdin === false);
                        }"""
                        await page.wait_for(pane_ready)

                        # Open both tabs, keeping sess_a active and sess_b hidden in background.
                        await page.evaluate(f"smaWorkspace.openSession({json.dumps(sess_b.id)}, false)")
                        await page.wait_for(pane_ready)
                        await page.evaluate(f"smaWorkspace.openSession({json.dumps(sess_a.id)}, false)")
                        await page.wait_for(pane_ready)

                        # 1) Hidden multi-chunk (>32 KiB, <256 KiB) snapshot on sess_b must preserve chunk 0 and unlock stdin.
                        for client in list(daemon.hub.clients.values()):
                            if sess_b.id in client.subscriptions:
                                daemon.hub.refresh_subscriptions(client, [sess_b.id])
                        await asyncio.sleep(0.25)

                        await page.evaluate(f"smaWorkspace.openSession({json.dumps(sess_b.id)}, false)")
                        await page.wait_for(pane_ready)
                        await page.evaluate("smaWorkspace.terminal.focus()")
                        await page.type_keys("ECHO_HIDDEN_CHUNK_OK")
                        await page.wait_for(
                            """() => {
                                const b = smaWorkspace.terminal.buffer.active;
                                for (let i = 0; i < b.length; i++)
                                    if (b.getLine(i)?.translateToString(true).includes('ECHO_HIDDEN_CHUNK_OK')) return true;
                                return false;
                            }""",
                            timeout=8.0,
                        )

                        # 2) Hidden >256 KiB overflow (deferredSnapshot) + switching away mid-recovery + second overflow
                        # must not deadlock recoveryPending or leave chunkedReplay/disableStdin stuck.
                        sess_a.pump.remember((b"OVERFLOW_A_" + b"X" * 70 + b"\r\n") * 4500)  # ~370 KiB
                        for client in list(daemon.hub.clients.values()):
                            if sess_a.id in client.subscriptions:
                                daemon.hub.refresh_subscriptions(client, [sess_a.id])
                        await asyncio.sleep(0.25)

                        await page.evaluate(
                            f"""(() => {{
                                smaWorkspace.openSession({json.dumps(sess_a.id)}, false);
                                smaWorkspace.openSession({json.dumps(sess_b.id)}, false);
                            }})()"""
                        )
                        for client in list(daemon.hub.clients.values()):
                            if sess_a.id in client.subscriptions:
                                daemon.hub.refresh_subscriptions(client, [sess_a.id])
                        await asyncio.sleep(0.25)

                        await page.evaluate(f"smaWorkspace.openSession({json.dumps(sess_a.id)}, false)")
                        await page.wait_for(pane_ready)
                        await page.evaluate("smaWorkspace.terminal.focus()")
                        await page.type_keys("ECHO_DEFERRED_RECOVER_OK")
                        await page.wait_for(
                            """() => {
                                const b = smaWorkspace.terminal.buffer.active;
                                for (let i = 0; i < b.length; i++)
                                    if (b.getLine(i)?.translateToString(true).includes('ECHO_DEFERRED_RECOVER_OK')) return true;
                                return false;
                            }""",
                            timeout=8.0,
                        )

                        # 3) Scrolled-up reading history (!followOutput && baseY > 0) during an unsolicited
                        # multi-chunk snapshot must skip all chunks cleanly and restore disableStdin === false.
                        scrolled = await page.evaluate(
                            """(() => {
                                const p = smaWorkspace.activePane;
                                p.term.scrollLines(-10);
                                p.followOutput = false;
                                return {
                                    baseY: p.term.buffer.active.baseY,
                                    viewportY: p.term.buffer.active.viewportY,
                                    follow: p.followOutput
                                };
                            })()"""
                        )
                        assert scrolled["baseY"] > 0 and scrolled["viewportY"] < scrolled["baseY"]
                        assert scrolled["follow"] is False

                        for client in list(daemon.hub.clients.values()):
                            if sess_a.id in client.subscriptions:
                                daemon.hub.refresh_subscriptions(client, [sess_a.id])
                        await asyncio.sleep(0.3)
                        await page.wait_for(pane_ready)

                        # Return to bottom via scroll toolbar button and verify real keyboard echo.
                        await page.evaluate(
                            """(() => {
                                const btns = [...document.querySelectorAll('.pane.active .pane-scroll button')];
                                btns.find(b => b.textContent.includes('到末尾'))?.click();
                            })()"""
                        )
                        await page.wait_for(pane_ready)
                        await page.evaluate("smaWorkspace.terminal.focus()")
                        await page.type_keys("ECHO_AFTER_SCROLL_OK")
                        await page.wait_for(
                            """() => {
                                const b = smaWorkspace.terminal.buffer.active;
                                for (let i = 0; i < b.length; i++)
                                    if (b.getLine(i)?.translateToString(true).includes('ECHO_AFTER_SCROLL_OK')) return true;
                                return false;
                            }""",
                            timeout=8.0,
                        )
                        assert not page.exceptions, page.exceptions
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)


def test_frontend_modern_chunks_subscribe_does_not_block_keystrokes_during_slow_footer(tmp_path):
    """Window 7 keystrokes must reach PTY immediately through Frontend even while Window 6 runs a slow footer_patch."""
    import threading
    from supermonoagent.frontend import Frontend
    from supermonoagent.protocol import OP_INPUT_SESSION, pack

    async def check():
        async with isolated_host() as (daemon, direct, _uplink):
            win6 = daemon.hub.open_window("窗口 6", owner=daemon.token)
            sess6 = daemon.hub.open_cli(win6.id, "powershell")
            win7 = daemon.hub.open_window("窗口 7", owner=daemon.token)
            sess7 = daemon.hub.open_cli(win7.id, "powershell")
            sess6.pump.remember(b"W" * (96 * 1024))
            sess7.pump.remember(b"PS C:\\Users\\apple> ")

            footer_entered = threading.Event()
            release_footer = threading.Event()

            def slow_footer(*_args):
                footer_entered.set()
                release_footer.wait(3.0)
                return FOOTER

            sess6.pty.footer_patch = slow_footer
            backend_http = direct.replace("ws://", "http://", 1).removesuffix("/ws")
            owner_file = tmp_path / "token"
            owner_file.write_text(daemon.token, encoding="utf-8")
            frontend = Frontend(backend_http, tmp_path / "themes.json", owner_token_file=owner_file)
            frontend.footer_recovery.supplement = lambda *_: None
            try:
                async with serve(frontend.handler, "127.0.0.1", 0, compression=None) as fe_server:
                    fe_port = fe_server.sockets[0].getsockname()[1]
                    async with connect(
                        f"ws://127.0.0.1:{fe_port}/ws",
                        origin=f"http://127.0.0.1:{fe_port}",
                        compression=None,
                        max_size=1024 * 1024,
                        proxy=None,
                    ) as client_ws:
                        await client_ws.send(
                            pack_json(
                                OP_HELLO,
                                {
                                    "token": "",
                                    "multiplex": True,
                                    "reliable": True,
                                    "history_context": 1,
                                    "history_resume": 1,
                                    "history_chunks": 1,
                                },
                            )
                        )
                        await receive_op(client_ws, OP_HELLO_OK)

                        # Subscribe to both sessions and immediately send a keystroke to Window 7
                        # without waiting for Window 6's slow footer_patch to finish.
                        t_start = time.perf_counter()
                        await client_ws.send(pack_json(OP_SUBSCRIBE, {"sessions": [sess6.id, sess7.id]}))
                        assert await asyncio.to_thread(footer_entered.wait, 2.0)
                        await client_ws.send(pack(OP_INPUT_SESSION, sess7.id.encode() + b"\0pwd\r"))

                        deadline = time.monotonic() + 0.8
                        while time.monotonic() < deadline and bytes(sess7.pty.written) != b"pwd\r":
                            await asyncio.sleep(0.02)
                        elapsed = time.perf_counter() - t_start
                        assert bytes(sess7.pty.written) == b"pwd\r", f"Keystroke blocked behind slow footer ({elapsed:.2f}s)"
                        release_footer.set()
            finally:
                release_footer.set()
                await frontend.close_updates()

    asyncio.run(check())


def test_targeted_refresh_sessions_replays_only_requested_pane_in_priority_order():
    """targeted_refresh replays only the recovering pane and preserves active-tab-first replay ordering."""
    async def check():
        async with isolated_host() as (daemon, direct, _uplink):
            w1 = daemon.hub.open_window("窗口 A", owner=daemon.token)
            s1 = daemon.hub.open_cli(w1.id, "powershell")
            w2 = daemon.hub.open_window("窗口 B", owner=daemon.token)
            s2 = daemon.hub.open_cli(w2.id, "powershell")
            # Put the lexicographically LARGER session ID first (active tab) to prove
            # Hub preserves requested priority order rather than sorting alphabetically.
            s_fg, s_bg = sorted([s1, s2], key=lambda s: s.id, reverse=True)
            assert s_fg.id > s_bg.id
            s_bg.pump.remember(b"BG_DATA")
            s_fg.pump.remember(b"FG_DATA")

            headers = {"Authorization": "Bearer " + daemon.token}
            async with connect(direct, additional_headers=headers, compression=None) as ws:
                await ws.send(
                    pack_json(
                        OP_HELLO,
                        {
                            "token": daemon.token,
                            "multiplex": True,
                            "reliable": True,
                            "history_context": 1,
                            "history_resume": 1,
                            "history_chunks": 1,
                        },
                    )
                )
                hello = json.loads(await receive_op(ws, OP_HELLO_OK))
                assert hello["capabilities"]["targeted_refresh"] == 1

                # Request active tab first even though s_bg.id is lexicographically smaller.
                await ws.send(pack_json(OP_SUBSCRIBE, {"sessions": [s_fg.id, s_bg.id]}))
                seen_order = []
                got_first_state = False
                async with asyncio.timeout(3):
                    while len(seen_order) < 2 or not got_first_state:
                        op, pay = unpack(await ws.recv())
                        if op == OP_HISTORY_CONTEXT:
                            sid, _ctx, _data = unpack_history_context(pay)
                            seen_order.append(sid)
                        elif op == OP_HELLO_OK:
                            got_first_state = True
                assert seen_order == [s_fg.id, s_bg.id]

                # Now targeted refresh ONLY s_fg; s_bg must NOT replay again and must remain subscribed.
                await ws.send(
                    pack_json(
                        OP_SUBSCRIBE,
                        {"sessions": [s_fg.id, s_bg.id], "refresh_sessions": [s_fg.id]},
                    )
                )
                refreshed = []
                got_sessions_state = False
                async with asyncio.timeout(3):
                    while not got_sessions_state or not refreshed:
                        op, pay = unpack(await ws.recv())
                        if op == OP_HISTORY_CONTEXT:
                            sid, _ctx, _data = unpack_history_context(pay)
                            refreshed.append(sid)
                        elif op == OP_HELLO_OK:
                            state = json.loads(pay)
                            assert set(state["controls"]) == {s_fg.id, s_bg.id}
                            got_sessions_state = True
                assert refreshed == [s_fg.id]

    asyncio.run(check())


def test_clipboard_beacon_skips_ui_url_query_when_format_state_unchanged(monkeypatch):
    from supermonoagent import desktop_files as D

    class _Evt:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, fn):
            self.handlers.append(fn)
            return self

    url_queries = 0
    js_calls = []

    class _Win:
        def __init__(self):
            self.url = "http://127.0.0.1:6771/workspace"
            self.events = SimpleNamespace(before_load=_Evt(), loaded=_Evt(), closed=_Evt())

        def expose(self, *_fns):
            pass

        def get_current_url(self):
            nonlocal url_queries
            url_queries += 1
            return self.url

        def run_js(self, script):
            js_calls.append(script)

    has_files = [False]
    ticks = 0
    win = _Win()
    df = D.DesktopFiles(win, win.url)
    # Prevent real background thread startup inside _loaded; drive _beacon deterministically.
    df._thread = object()
    df._loaded()
    url_queries_after_load = url_queries

    def fake_has_sources():
        return has_files[0]

    def fake_wait(_timeout):
        nonlocal ticks
        ticks += 1
        if ticks == 4:
            has_files[0] = True
        elif ticks >= 7:
            df._closed.set()
        return df._closed.is_set()

    monkeypatch.setattr(D, "has_clipboard_sources", fake_has_sources)
    monkeypatch.setattr(df._closed, "wait", fake_wait)
    df._beacon()

    # Across 7 beacon ticks (with only 2 distinct states: False then True),
    # get_current_url() must only be called on the 2 state transitions, not all 7 ticks.
    assert url_queries - url_queries_after_load == 2
    assert [c for c in js_calls if c.startswith("window.supermonoClipboardHasFiles=")] == [
        "window.supermonoClipboardHasFiles=false",
        "window.supermonoClipboardHasFiles=true",
    ]

