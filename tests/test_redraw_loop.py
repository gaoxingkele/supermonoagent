"""A partial snapshot must not start an endless redraw -> repaint -> snapshot loop (Codex flicker)."""

import asyncio
from pathlib import Path

import pytest
from websockets.asyncio.server import serve

from test_client_integration import isolated_host


def test_overflow_snapshots_do_not_loop_redraws():
    playwright = pytest.importorskip("playwright.async_api")
    edge = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
    if not edge.exists():
        pytest.skip("Local Edge required")
    asyncio.run(_exercise(playwright, edge))


def _repaint(cols, rows):
    # A full-screen TUI repaint large enough to overflow the 128 KiB pending batch.
    line = ("x" * max(1, cols - 1)).encode()
    body = b"\x1b[2J\x1b[H" + b"\r\n".join(line for _ in range(rows))
    return body * (160 * 1024 // len(body) + 1)


async def _exercise(playwright, edge):
    async with isolated_host() as (daemon, _direct, _relay):
        window = daemon.hub.open_window("Codex loop", owner=daemon.token)
        session = daemon.hub.open_cli(window.id, "cmd")
        resizes = []

        def resize(cols, rows):
            resizes.append((cols, rows))
            session.pty.inbox.put(_repaint(cols, rows))
        session.pty.resize = resize

        async with serve(daemon.handle_socket, "127.0.0.1", 0, process_request=daemon.serve_http) as server:
            async with playwright.async_playwright() as runtime:
                browser = await runtime.chromium.launch(executable_path=str(edge), headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 1100, "height": 760})
                    await page.goto(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/workspace?direct=1&renderer=dom#token={daemon.token}")
                    await page.wait_for_function("""() => {
                        const s=window.smaWorkspace;if(!s?.connected||!s.terminal)return false;
                        const p=s.panes.get(s.activeSession),c=s.controls[p.sid];
                        return c?.owner&&!p.resizeRequest&&!p.writing;
                    }""", timeout=15000)
                    await asyncio.sleep(3)
                    before = len(resizes)
                    # Live output overflow -> history snapshot (partial after any resize).
                    session.pty.inbox.put(_repaint(session.cols, session.rows))
                    await asyncio.sleep(12)
                    loop_resizes = len(resizes) - before
                    assert loop_resizes == 0, f"unsolicited overflow triggered redraw loop: {loop_resizes} resizes in 12 s: {resizes[before:]}"
                finally:
                    await browser.close()
