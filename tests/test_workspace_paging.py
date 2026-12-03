"""Paging controls must survive reconnect and application screen cleanup."""
import asyncio
from pathlib import Path

import pytest
from websockets.asyncio.server import serve

from test_client_integration import isolated_host
from test_windows_agent_modes import select_visible_agent_mode

EDGE=Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe')


@pytest.mark.parametrize('boundary',['reconnect','erase-scrollback'])
def test_history_buttons_keep_working(boundary):
    playwright=pytest.importorskip('playwright.async_api')
    if not EDGE.exists():pytest.skip('Hidden Edge required')
    asyncio.run(check_paging(playwright,boundary))


async def check_paging(playwright,boundary):
    async with isolated_host() as (daemon,_direct,_relay):
        window=daemon.hub.open_window('Paging fixture',owner=daemon.token)
        session=daemon.hub.open_cli(window.id,'cmd')
        async with serve(daemon.handle_socket,'127.0.0.1',0,process_request=daemon.serve_http) as server:
            async with playwright.async_playwright() as runtime:
                browser=await runtime.chromium.launch(executable_path=str(EDGE),headless=True)
                try:
                    page=await browser.new_page(viewport={'width':1100,'height':760})
                    await page.goto(f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/workspace?direct=1&renderer=dom#token={daemon.token}')
                    await page.wait_for_function('window.smaWorkspace?.connected&&smaWorkspace.activePane?.ready')
                    session.pty.inbox.put(('\r\n'+''.join(f'PAGING_ROW_{i:03d}\r\n' for i in range(200))).encode())
                    await page.wait_for_function('smaWorkspace.terminal.buffer.active.baseY>150&&!smaWorkspace.activePane.writing&&!smaWorkspace.activePane.frames.length&&!smaWorkspace.activePane.resizeRequest&&!smaWorkspace.activePane.redrawAfterReplay')
                    await page.evaluate('window.originalPagingPane=smaWorkspace.activePane;window.originalPagingGeneration=smaWorkspace.activePane.host.generation;window.originalPagingSnapshots=smaWorkspace.metrics.snapshots;window.originalPagingResumes=smaWorkspace.metrics.historyResumes')
                    if boundary=='reconnect':
                        for socket in list(server.connections):await socket.close(code=1012,reason='Test-owned reconnect')
                        # Empty replay flags also hold before the first new snapshot or exact resume.
                        await page.wait_for_function('smaWorkspace.connected&&smaWorkspace.activePane===originalPagingPane&&smaWorkspace.activePane.host.generation>originalPagingGeneration&&(smaWorkspace.metrics.snapshots>originalPagingSnapshots||smaWorkspace.metrics.historyResumes>originalPagingResumes)&&smaWorkspace.activePane.ready&&!smaWorkspace.activePane.replayPending&&!smaWorkspace.activePane.writing&&!smaWorkspace.activePane.frames.length&&!smaWorkspace.activePane.resizeRequest&&!smaWorkspace.activePane.redrawAfterReplay')
                    else:
                        session.pty.inbox.put(b'\x1b[3J\x1b[H\x1b[2JAFTER_SCREEN_CLEANUP')
                        await page.wait_for_function("smaWorkspace.terminal.buffer.active.getLine(smaWorkspace.terminal.buffer.active.baseY)?.translateToString(true).includes('AFTER_SCREEN_CLEANUP')")
                    assert await page.evaluate('smaWorkspace.terminal.buffer.active.baseY>100'), 'Application cleanup discarded every history row'
                    await page.evaluate("""() => {
                      const p=smaWorkspace.activePane,t=p.term;window.followChanges=[];window.scrollCalls=[];window.resetCalls=[];
                      let follow=p.followOutput;
                      Object.defineProperty(p,'followOutput',{get:()=>follow,set:value=>{followChanges.push({value,stack:new Error().stack});follow=value;}});
                      const bottom=t.scrollToBottom.bind(t);t.scrollToBottom=()=>{scrollCalls.push({bottom:true,stack:new Error().stack});bottom();};
                      const line=t.scrollToLine.bind(t);t.scrollToLine=row=>{scrollCalls.push({row,stack:new Error().stack});line(row);};
                      const reset=t.reset.bind(t);t.reset=()=>{resetCalls.push(new Error().stack);reset();};
                      window.bufferScrolls=[];window.resizeCalls=[];
                      const service=t._core._bufferService,scroll=service.scrollLines;
                      service.scrollLines=function(...args){bufferScrolls.push({args,stack:new Error().stack});return scroll.apply(this,args);};
                      const resize=t.resize.bind(t);t.resize=(cols,rows)=>{resizeCalls.push({cols,rows,stack:new Error().stack});resize(cols,rows);};
                    }""")
                    await page.get_by_role('button',name='向上翻动一页历史',exact=True).click()
                    await page.wait_for_function('smaWorkspace.terminal.buffer.active.viewportY<smaWorkspace.terminal.buffer.active.baseY',timeout=2000)
                    before=await page.evaluate('''()=>{const b=smaWorkspace.terminal.buffer.active;return {viewport:b.viewportY,line:b.getLine(b.viewportY)?.translateToString(true)};}''')
                    session.pty.inbox.put(b'\r\nFRESH_WHILE_READING')
                    await page.wait_for_function('!smaWorkspace.activePane.writing&&!smaWorkspace.activePane.frames.length')
                    await asyncio.sleep(.1)
                    print('PAGING_DEBUG', await page.evaluate('JSON.stringify({followChanges,scrollCalls,resetCalls,bufferScrolls,resizeCalls})'))
                    assert await page.evaluate('''()=>{const b=smaWorkspace.terminal.buffer.active;return {viewport:b.viewportY,line:b.getLine(b.viewportY)?.translateToString(true)};}''')==before, await page.evaluate('({followChanges,scrollCalls,resetCalls,bufferScrolls,resizeCalls})')
                    assert not await page.evaluate('resetCalls.length')
                    assert not await page.evaluate('resizeCalls.length')
                    await page.get_by_role('button',name='翻到最早的历史输出',exact=True).click()
                    await page.wait_for_function('smaWorkspace.terminal.buffer.active.viewportY===0')
                    await page.get_by_role('button',name='翻到最新输出并恢复自动跟随',exact=True).click()
                    await page.wait_for_function('smaWorkspace.activePane.followOutput&&smaWorkspace.terminal.buffer.active.viewportY===smaWorkspace.terminal.buffer.active.baseY')
                    assert not session.pty.written
                finally:
                    await browser.close()


@pytest.mark.parametrize('agent',['codex','unknown','cosmetic-codex'])
def test_alternate_paging_is_explicit_and_agent_scoped(agent):
    playwright=pytest.importorskip('playwright.async_api')
    if not EDGE.exists():pytest.skip('Hidden Edge required')
    asyncio.run(check_alternate(playwright,agent))


async def check_alternate(playwright,agent):
    async with isolated_host() as (daemon,_direct,_relay):
        window=daemon.hub.open_window('Codex paging' if agent!='unknown' else 'Unknown full-screen tool',owner=daemon.token)
        session=daemon.hub.open_cli(window.id,'cmd')
        other_window=daemon.hub.open_window('Unrelated terminal',owner=daemon.token)
        other=daemon.hub.open_cli(other_window.id,'cmd')
        async with serve(daemon.handle_socket,'127.0.0.1',0,process_request=daemon.serve_http) as server:
            async with playwright.async_playwright() as runtime:
                browser=await runtime.chromium.launch(executable_path=str(EDGE),headless=True)
                try:
                    page=await browser.new_page(viewport={'width':1100,'height':760})
                    await page.goto(f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/workspace?direct=1&renderer=dom#token={daemon.token}')
                    await page.wait_for_function('window.smaWorkspace?.connected&&smaWorkspace.activePane?.ready')
                    await page.evaluate('id=>smaWorkspace.openHostSession("local",id)',session.id)
                    if agent=='cosmetic-codex':await select_visible_agent_mode(page, 'codex')
                    marker=b'\x1b]7501;app=codex;state=ready\x07' if agent=='codex' else b''
                    session.pty.inbox.put(marker+b'\x1b[?1049h\x1b[HALTERNATE_PAGING')
                    await page.wait_for_function('smaWorkspace.terminal.buffer.active.type==="alternate"&&!smaWorkspace.activePane.writing')
                    assert not session.pty.written
                    for title in ('向上翻动一页历史','向下翻动一页历史','翻到最早的历史输出','翻到最新输出并恢复自动跟随'):
                        await page.get_by_role('button',name=title,exact=True).click()
                    expected=b'\x1b[5~\x1b[6~\x1b[1;5H\x1b[1;5F' if agent=='codex' else b''
                    async with asyncio.timeout(3):
                        while bytes(session.pty.written)!=expected:await asyncio.sleep(.01)
                    assert not other.pty.written
                    assert await page.locator('.pane:not([hidden]) .history-note').is_visible()
                finally:
                    await browser.close()
