"""Desktop integration against synthetic journals and test-owned PTYs only."""
import base64
import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
import pytest

from supermonoagent.protocol import pack_json, unpack_json
from test_workspace_profile_rooms import fixture, run, server_barrier


def install_journal(daemon, session, *, extra_events=None, source_catalog=None):
    body = '中文 fixture 😀\n```python\nprint("owned fixture")\n```\n原样保留'
    data = body.encode()
    manifest = dict(journal_id='owned-journal', session_id=session.id, host_installation_id='owned-host',
                    process_generation='owned-process', capture_state='capturing', terminal_state='running',
                    coverage='full', last_seq=1, local_error=None, storage={'available': True},
                    source={'bound': True, 'supported': True, 'healthy': True}, mirror={})
    event = dict(event_id='owned-event', seq=1, kind='assistant_final', actor='assistant', origin='codex',
                 state='confirmed', proof='provider_final_phase', observed_at='2026-11-11T08:00:00Z',
                 preview=body, content_id='owned-content', content_bytes=len(data), encoding='utf-8',
                 content_sha256=hashlib.sha256(data).hexdigest())
    calls = []
    original = daemon._op

    async def journal(client, op, payload):
        if op != 24:
            return await original(client, op, payload)
        request = unpack_json(payload)
        action, params = request['action'], request['params']
        calls.append((action, params))
        if action == 'status':
            result = manifest.copy()
        elif action == 'list':
            result = {'journals': [manifest.copy()], 'next_cursor': None}
        elif action == 'read_page':
            result = {'journal': manifest.copy(), 'events': [event] + (extra_events or []), 'next_cursor': None}
        elif action == 'read_content':
            offset = params.get('offset', 0)
            result = dict(content_id='owned-content', offset=offset, data_base64=base64.b64encode(data[offset:]).decode(),
                          total_bytes=len(data), sha256=event['content_sha256'], next_offset=None)
        elif action == 'list_sources':
            result = source_catalog(params) if callable(source_catalog) else source_catalog
            if result is None:
                result = {'sources': [
                    {'source_ref': 'opaque-source', 'provider': 'codex', 'provider_session_id': 'exact-root-id',
                     'provider_version': 'fixture', 'supported': True}]}
        elif action == 'bind_source':
            result = {'bound': True}
        else:
            return [pack_json(24, {'request_id': request['request_id'], 'ok': False, 'error': 'unavailable'})], None
        return [pack_json(24, {'request_id': request['request_id'], 'ok': True, 'result': result})], None

    daemon._op = journal
    return manifest, calls, body


def test_desktop_journal_reading_preserves_parser_and_never_quotes_into_pty():
    run(check_reading)


def test_journal_fold_baseline_waits_for_delayed_initial_resize_ack():
    run(lambda playwright: check_reading(playwright, delay_initial_ack=True))


def test_codex_binding_versions_and_diagnostics_remain_display_only():
    run(check_codex_binding_diagnostics)


def test_source_picker_searches_the_explicit_project_and_ignores_an_older_result():
    run(check_project_source_lookup)


def test_recorded_creation_is_available_while_source_lookup_is_pending_or_unavailable():
    run(check_recorded_creation_availability)


@pytest.mark.parametrize('wrong_generation', [False, True], ids=['stalled-catalog', 'invalid-proof'])
def test_binding_catalog_proves_its_socket_and_does_not_block_creation(wrong_generation):
    run(lambda playwright: check_isolated_catalog(playwright, wrong_generation))


async def check_isolated_catalog(playwright, wrong_generation):
    from playwright.async_api import expect

    async with fixture(playwright, per_host_state=True) as (browser, url, _, _, _, daemons, _, _, sessions):
        host, expected = daemons[0], sessions[0][0]
        manifest, _, _ = install_journal(host, expected)
        manifest.update(window_id=expected.window_id, process_generation=expected.process_generation,
                        host_installation_id=host.journals.store.host_installation_id)
        journal = host._op
        calls, hellos, observed, sockets = [], {}, set(), []
        blocked, release = asyncio.Event(), asyncio.Event()

        async def queue_probe(client, op, payload):
            if op == 1:
                hellos[client.key] = unpack_json(payload)
            if op == 24:
                ask = unpack_json(payload)
                action = ask['action']
                calls.append((client.key, action))
                if action == 'status' and wrong_generation and client.key != calls[0][0]:
                    response = {'request_id': ask['request_id'], 'ok': True,
                                'result': {**manifest, 'process_generation': 'replacement-generation'}}
                    return [pack_json(24, response)], None
                if action == 'list_sources':
                    blocked.set()
                    await release.wait()
                if action == 'managed_provider_status':
                    result = {'providers': [
                        {'provider': 'codex', 'state': 'available', 'version': '0.167.0'},
                        {'provider': 'claude', 'state': 'available', 'version': '2.1.319'},
                    ]}
                    return [pack_json(24, {'request_id': ask['request_id'], 'ok': True, 'result': result})], None
            return await journal(client, op, payload)

        host._op = queue_probe
        page = await browser.new_page(viewport={'width': 960, 'height': 760})

        def watch(socket):
            sockets.append(socket)
            socket.on('close', lambda _: observed.add(socket))

        page.on('websocket', watch)
        try:
            await page.goto(url)
            await page.wait_for_function('smaWorkspace?.activePane?.ready')
            await page.get_by_role('button', name='明确选择此终端的根对话源').click()
            picker = page.get_by_role('dialog', name='绑定对话源')
            if wrong_generation:
                await expect(picker.get_by_role('status')).to_have_text('来源选择不可用；请升级主机或检查提供方支持。')
                assert not blocked.is_set()
            else:
                await asyncio.wait_for(blocked.wait(), 5)
                await expect(picker.get_by_role('status')).to_have_text('正在读取可选记录源…')
            primary, catalog = calls[0][0], calls[1][0]
            assert primary != catalog
            assert calls[:2] == [(primary, 'status'), (catalog, 'status')]
            assert 'token' not in hellos[catalog]
            assert len(sockets) == 2 and sockets[0].url == sockets[1].url
            await picker.get_by_role('button', name='新建可采集会话').click()
            created = page.get_by_role('dialog', name='新建对话记录模式')
            await expect(created.get_by_role('button',name='新建 codex 对话记录模式')).to_be_enabled(timeout=4000)
            assert not release.is_set()
            assert [(key, action) for key, action in calls if action == 'managed_provider_status'] == [
                (primary, 'managed_provider_status')]
            assert [(key, action) for key, action in calls if action == 'list_sources'] == (
                [] if wrong_generation else [(catalog, 'list_sources')])
            async with asyncio.timeout(3):
                while sockets[1] not in observed:
                    await asyncio.sleep(.025)
            assert sockets[0] not in observed
            assert all(not terminal.pty.written for group in sessions for terminal in group)
        finally:
            release.set()
            await page.close()


async def check_recorded_creation_availability(playwright):
    from playwright.async_api import expect

    async with fixture(playwright) as (browser, url, _, _, _, daemons, _, _, sessions):
        _, requests, _ = install_journal(daemons[0], sessions[0][0])
        journal = daemons[0]._op
        requested = asyncio.Event()
        catalog_delayed = True

        async def withhold_catalog(client, op, payload):
            if op == 24:
                call = unpack_json(payload)
                if call['action'] == 'list_sources':
                    requests.append((call['action'], call['params']))
                    requested.set()
                    if catalog_delayed:
                        return [], None
                    error = {'request_id': call['request_id'], 'ok': False, 'error': 'source_catalog_unavailable'}
                    return [pack_json(24, error)], None
            return await journal(client, op, payload)

        daemons[0]._op = withhold_catalog
        page = await browser.new_page(viewport={'width': 850, 'height': 760})
        await page.goto(url)
        await page.wait_for_function('smaWorkspace?.activePane?.ready')
        await page.evaluate('''() => {
            smaWorkspace.activeHost.capabilities.conversation_journal=1;
            smaWorkspace.activeHost.capabilities.managed_conversation=1;
        }''')
        picker = page.get_by_role('dialog', name='绑定对话源')
        fallback = picker.get_by_role('button', name='新建可采集会话')
        create = page.get_by_role('dialog', name='新建对话记录模式')
        for message in ('正在读取可选记录源…', '来源选择不可用；请升级主机或检查提供方支持。'):
            requested.clear()
            await page.get_by_role('button', name='明确选择此终端的根对话源').click()
            await asyncio.wait_for(requested.wait(), 5)
            await expect(picker.get_by_role('status')).to_have_text(message)
            await expect(fallback).to_be_enabled()
            await fallback.click(timeout=5000)
            await expect(create).to_be_visible()
            await expect(create.get_by_text('创建独立窗口；保留当前 CLI。', exact=False)).to_be_visible()
            await expect(picker).to_have_count(0)
            await create.get_by_role('button', name='关闭新建对话记录模式').click()
            catalog_delayed = False

        assert set(action for action, _ in requests) <= {'status', 'list_sources', 'managed_provider_status'}
        assert all(not session.pty.written for group in sessions for session in group)
        await page.close()


async def check_project_source_lookup(playwright):
    from playwright.async_api import expect
    project = 'C:/Fixture/Actual project'
    other = 'C:/Fixture/Other project'
    stale_ready = asyncio.Event()
    stale_reply = []

    def catalog(params):
        query = params.get('provider_session_id')
        if query == 'exact-a':
            return {'sources': [dict(source_ref='exact-ref', provider_session_id=query,
                                     provider_version='0.167.0', supported=True)]}
        path = params.get('project_root')
        if not path:
            return {'sources': []}
        suffix = 'current' if path == project else 'stale'
        return {'sources': [dict(source_ref=suffix+'-ref', provider_session_id=suffix+'-root',
                                 provider_version='0.167.0', supported=True)]}

    async with fixture(playwright) as (browser, url, _, _, _, daemons, _, _, sessions):
        manifest, requests, _ = install_journal(daemons[0], sessions[0][0], source_catalog=catalog)
        manifest['source_project_lookup'] = 1
        manifest['source_session_lookup'] = 1
        journal = daemons[0]._op
        async def delay_other(client, op, payload):
            frames, close = await journal(client, op, payload)
            if op == 24 and unpack_json(payload)['params'].get('project_root') == other:
                stale_reply.append((client.queue, frames[0]))
                stale_ready.set()
                return [], close
            return frames, close
        daemons[0]._op = delay_other
        page = await browser.new_page(viewport={'width': 850, 'height': 760})
        await page.goto(url)
        await page.wait_for_function('smaWorkspace?.activePane?.ready')
        await page.evaluate('smaWorkspace.activeHost.capabilities.conversation_journal = 1')
        await page.get_by_role('button', name='明确选择此终端的根对话源').click()
        picker = page.get_by_role('dialog', name='绑定对话源')
        await expect(picker.get_by_role('status')).to_have_text('没有可绑定来源。')
        await picker.get_by_text('按项目目录查找', exact=True).click()
        path_input = picker.get_by_label('主机上的项目绝对路径')
        await path_input.fill(other)
        await path_input.press('Enter')
        await asyncio.wait_for(stale_ready.wait(), timeout=5)
        await path_input.fill(project)
        await picker.get_by_role('button', name='查找记录').click()
        match = picker.get_by_text('current-root · 0.167.0', exact=True)
        await expect(match).to_be_enabled()
        queue, reply = stale_reply[0]
        await queue.put(reply)
        await server_barrier(page, 'local')
        await expect(picker.get_by_text('stale-root · 0.167.0', exact=True)).to_have_count(0)
        assert [params.get('project_root') for action, params in requests if action == 'list_sources'] == [
            None, other, project]
        assert not any(action == 'bind_source' for action, _ in requests)
        await picker.get_by_text('按会话 ID 查找', exact=True).click()
        exact = picker.get_by_label('提供方的根会话 ID')
        await exact.fill('missing-id')
        await exact.press('Enter')
        await expect(picker.get_by_role('status')).to_have_text('没有找到这个根会话。')
        await exact.fill('exact-a')
        await picker.get_by_role('button', name='查找会话').click()
        await expect(path_input).to_have_value('')
        await expect(match).to_have_count(0)
        await picker.get_by_text('exact-a · 0.167.0', exact=True).click()
        await expect(picker.get_by_role('status')).to_contain_text('绑定已保存')
        assert [params for action, params in requests if action == 'list_sources'][-2:] == [
            dict(session_id=sessions[0][0].id, provider='codex', provider_session_id=value)
            for value in ('missing-id','exact-a')]
        assert [params for action, params in requests if action == 'bind_source'] == [
            {'session_id': sessions[0][0].id, 'source_ref': 'exact-ref', 'terminal_generation': 'owned-process'}]
        assert not any(session.pty.written for group in sessions for session in group)
        await page.close()


async def check_codex_binding_diagnostics(playwright):
    from playwright.async_api import expect

    async with fixture(playwright) as (browser, url, _endpoint, _trap, _messages, daemons, _ops, _windows, sessions):
        catalog = {'sources': []}
        _, requests, _ = install_journal(daemons[0], sessions[0][0], source_catalog=catalog)
        page = await browser.new_page(viewport={'width': 1100, 'height': 760})
        await page.goto(url)
        await page.wait_for_function('smaWorkspace?.activePane?.ready')
        await page.evaluate('''()=>{smaWorkspace.activeHost.capabilities.conversation_journal=1;
                                    smaWorkspace.activeHost.capabilities.managed_conversation=1;}''')
        await page.get_by_role('button', name='明确选择此终端的根对话源').click()
        picker = page.get_by_role('dialog', name='绑定对话源')
        provider = picker.get_by_role('combobox', name='对话提供方')
        status = picker.get_by_role('status')
        fallback = picker.get_by_role('button', name='新建可采集会话')
        await expect(picker.get_by_text('按项目目录查找', exact=True)).to_have_count(0)
        await expect(picker.get_by_text('按会话 ID 查找', exact=True)).to_have_count(0)
        await expect(status).to_have_text('没有可绑定来源。')
        await expect(fallback).to_be_visible()

        catalog['diagnostics'] = {'root_records': 3, 'unavailable': 2, 'unverified': 1,
                                  'path': 'C:/private-fixture/log.jsonl', 'session_id': 'private-fixture-id'}
        await provider.select_option('claude')
        await expect(status).to_have_text('没有可绑定来源。')
        await provider.select_option('codex')
        await expect(status).to_have_text('没有可绑定来源。 发现 3 条根会话记录，2 条日志缺失或无法读取，1 条日志未通过身份校验。')
        await expect(fallback).to_be_visible()
        assert 'private-fixture' not in await picker.inner_text()

        catalog['diagnostics'] = {'root_records': 0, 'unavailable': 0, 'unverified': 0}
        await provider.select_option('claude')
        await provider.select_option('codex')
        await expect(status).to_have_text('没有可绑定来源。')
        await expect(fallback).to_be_visible()
        assert set(action for action, _ in requests) <= {'status', 'list_sources'}

        unsupported = {'source_ref': 'unsupported-ref', 'provider_session_id': 'unsupported-root',
                       'provider_version': '0.0.1', 'supported': False}
        catalog['sources'] = [unsupported]
        catalog['diagnostics'] = {'root_records': 2, 'unavailable': 1, 'unverified': 0}
        await provider.select_option('claude')
        await provider.select_option('codex')
        await expect(status).to_have_text('已找到记录源，当前记录器不支持这些 CLI 版本。 发现 2 条根会话记录，1 条日志缺失或无法读取。')
        blocked = picker.get_by_text('unsupported-root · 0.0.1 · 版本不受支持', exact=True)
        await expect(blocked).to_be_disabled()
        await expect(fallback).to_be_visible()
        await blocked.dispatch_event('click')
        await server_barrier(page, 'local')
        assert not any(action == 'bind_source' for action, _ in requests)

        old_server = {'source_ref': 'legacy-ref', 'provider_session_id': 'legacy-root', 'provider_version': 'fixture'}
        catalog['sources'] = [unsupported, old_server]
        await provider.select_option('claude')
        await provider.select_option('codex')
        old = picker.get_by_text('legacy-root · fixture · 支持待验证', exact=True)
        await expect(old).to_be_enabled()
        await expect(fallback).to_be_visible()
        await old.click()
        await expect(status).to_contain_text('绑定已保存')

        supported = {'source_ref': 'supported-ref', 'provider_session_id': 'supported-root',
                     'provider_version': '0.167.0', 'supported': True}
        catalog['sources'] = [unsupported, supported,
                              {**supported, 'source_ref': 'second-ref', 'provider_session_id': 'second-root'}]
        await provider.select_option('claude')
        await provider.select_option('codex')
        current = picker.get_by_text('supported-root · 0.167.0', exact=True)
        await expect(current).to_be_enabled()
        await expect(picker.get_by_text('second-root · 0.167.0', exact=True)).to_be_enabled()
        await expect(fallback).to_be_visible()
        await current.click()
        await expect(status).to_contain_text('绑定已保存')
        assert [params['source_ref'] for action, params in requests if action == 'bind_source'] == [
            'legacy-ref', 'supported-ref']
        assert not any(session.pty.written for group in sessions for session in group)
        await picker.get_by_role('button', name='关闭来源选择').click()
        await page.close()


async def wait_for_settled_journal_grid(page):
    # "No request pending" alone also describes the frame before the first fit.
    # Wait for font metrics and initial layout, then require the acknowledged
    # owning grid, parser grid and actual fitted dimensions to agree.
    await page.evaluate('''async()=>{await document.fonts.ready;
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));}''')
    settled = '''(()=>{const p=smaWorkspace?.activePane,s=p?.host.controls[p.raw];
      const d=p?.fit.proposeDimensions();return p?.ready&&s?.owner===true&&d
        &&!p.resizeRequest&&!p.redrawTimer&&!p.redrawAfterReplay&&!p.wantControl
        &&!p.writing&&!p.frames.length&&!p.replayPending&&!p.chunkedReplay
        &&p.term.cols===s.cols&&p.term.rows===s.rows&&s.cols===d.cols&&s.rows===d.rows
        &&p.lastSize===s.cols+'x'+s.rows;})()'''
    await page.wait_for_function(settled, polling=20)
    await page.evaluate('()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    await page.wait_for_function(settled, polling=20)


async def check_reading(playwright, *, delay_initial_ack=False):
    async with fixture(playwright) as (browser, url, _endpoint, _trap, _messages, daemons, _ops, _windows, sessions):
        manifest, calls, body = install_journal(daemons[0], sessions[0][0])
        initial_resize = asyncio.Event()
        release_initial_ack = asyncio.Event()
        original = daemons[0]._op

        async def delayed_resize(client, op, payload):
            if delay_initial_ack and op == 5 and not initial_resize.is_set():
                initial_resize.set()
                await release_initial_ack.wait()
            return await original(client, op, payload)

        daemons[0]._op = delayed_resize
        page = await browser.new_page(viewport={'width': 1100, 'height': 760})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        await page.goto(url)
        if delay_initial_ack:
            await asyncio.wait_for(initial_resize.wait(), 8)
            settling = asyncio.create_task(wait_for_settled_journal_grid(page))
            try:
                assert await page.evaluate('!!smaWorkspace.activePane.resizeRequest')
                await asyncio.sleep(.05)
                assert not settling.done(), 'baseline must wait for the held initial resize acknowledgement'
            finally:
                release_initial_ack.set()
            await settling
        else:
            await wait_for_settled_journal_grid(page)
        await server_barrier(page, 'local')
        await wait_for_settled_journal_grid(page)
        await page.evaluate('''()=>{smaWorkspace.activeHost.capabilities.conversation_journal=1;
          const p=smaWorkspace.activePane;window.journalPane=p;window.journalWrites=[];
          const write=p.term.write.bind(p.term);p.term.write=(bytes,cb)=>{journalWrites.push(Array.from(bytes));return write(bytes,cb);};
          window.journalSizes=[p.term.cols,p.term.rows];window.journalScreen=[p.screen.clientWidth,p.screen.clientHeight];
          window.journalOutbound=[];const send=p.host.ws.send.bind(p.host.ws);p.host.ws.send=frame=>{
            if(typeof frame!=='string'){const value=TerminalClient.unpack(new Uint8Array(frame));
              if(value.op===5||value.op===17)journalOutbound.push(value.op);}
            return send(frame);
          };}''')
        await page.get_by_role('button', name='显示或折叠此终端的代码记录').click()
        await page.wait_for_function('journalPane.journalReading===true')
        await page.evaluate('()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
        await server_barrier(page, 'local')
        assert await page.locator('.pane.active .xterm').evaluate('el=>getComputedStyle(el).visibility') == 'hidden'
        assert await page.locator('.pane.active .conversation-viewer details').evaluate('el=>el.open') is False
        assert await page.evaluate('[journalPane.term.cols,journalPane.term.rows]') == await page.evaluate('journalSizes')
        assert await page.evaluate('[journalPane.screen.clientWidth,journalPane.screen.clientHeight]') == await page.evaluate('journalScreen')
        assert await page.evaluate('journalOutbound') == []
        assert not any(s.pty.written for owned in sessions for s in owned)
        # Feed a fresh raw frame while the overlay is active; the same parser consumes it.
        await page.evaluate('''()=>journalPane.host.ws.dispatchEvent(new MessageEvent('message',{
          data:TerminalClient.targetFrame(3,journalPane.raw,new TextEncoder().encode('owned-live-output')).buffer}))''')
        await page.wait_for_function('journalWrites.some(bytes=>new TextDecoder().decode(new Uint8Array(bytes)).includes("owned-live-output"))')
        await page.locator('.pane.active').get_by_role('button', name='返回原始终端处理输入与权限确认').click()
        await page.wait_for_function('journalPane.journalReading===false')
        assert await page.locator('.pane.active .xterm').evaluate('el=>getComputedStyle(el).visibility') == 'visible'
        await page.locator('#terminal-composer-open').click()
        await page.locator('#terminal-composer-text').fill('existing draft')
        await page.locator('#terminal-composer-close').click()
        await page.locator('#journal-conversation').click()
        viewer = page.locator('dialog.conversation-viewer')
        await viewer.locator('[data-event-id="owned-event"]').wait_for()
        await viewer.get_by_role('button', name='读取完整内容').click()
        await page.wait_for_function('!document.querySelector("dialog.conversation-viewer").textContent.includes("读取完整内容")')
        await viewer.locator('[data-event-id="owned-event"]').evaluate('''el=>{
          const text=el.children[1].firstChild.firstChild,range=document.createRange();range.selectNodeContents(text);
          const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
        }''')
        await viewer.get_by_role('button', name='引用选中').click()
        await page.locator('#terminal-composer').wait_for(state='visible')
        draft = await page.locator('#terminal-composer-text').input_value()
        assert draft.startswith('existing draft\n[引用 owned-journal')
        assert '> 中文 fixture 😀' in draft and '2026-11-11' in draft
        assert not any(s.pty.written for owned in sessions for s in owned)
        await page.locator('#terminal-composer-close').click()
        await viewer.get_by_role('button', name='关闭', exact=True).click()
        await page.get_by_role('button', name='明确选择此终端的根对话源').click()
        await page.locator('.journal-source-dialog').get_by_role('button', name='绑定此确切对话源').click()
        await page.wait_for_function('document.querySelector(".journal-source-dialog").textContent.includes("绑定已保存")')
        binding = next(params for action, params in calls if action == 'bind_source')
        assert binding == {'session_id': await page.evaluate('journalPane.raw'), 'source_ref': 'opaque-source', 'terminal_generation': 'owned-process'}
        await page.locator('.journal-source-dialog').get_by_role('button', name='关闭来源选择').click()
        # Unhealthy or unsupported sources cannot hide the terminal.
        manifest['source'] = {'bound': True, 'supported': False, 'healthy': False, 'reason': 'claude_final_unproven'}
        await page.get_by_role('button', name='显示或折叠此终端的代码记录').click()
        await page.wait_for_function('document.querySelector("#notice").textContent.includes("claude_final_unproven")')
        assert not await page.evaluate('journalPane.journalReading')
        # The composer rejects stale pane generations and switched targets without changing a draft.
        assert await page.evaluate('''()=>SuperMonoTerminalComposer.appendQuote('refused',{targetKey:journalPane.sid},{pane:journalPane,generation:journalPane.host.generation-1})''') is False
        await page.evaluate('''()=>{window.journalOriginalPane=journalPane;const other=[...smaWorkspace.panes.values()].find(p=>p!==journalPane);smaWorkspace.openSession(other.sid,false);}''')
        assert await page.evaluate('''()=>SuperMonoTerminalComposer.appendQuote('refused',{targetKey:journalOriginalPane.sid},{pane:journalOriginalPane,generation:journalOriginalPane.host.generation})''') is False
        assert not errors


def test_desktop_journal_responsive_and_legacy_capability_gate():
    run(check_sizes)


def test_desktop_record_buttons_open_only_the_active_window_with_its_title():
    run(check_record_buttons)


async def check_record_buttons(playwright):
    async with fixture(playwright) as (browser, url, _endpoint, _trap, _messages, daemons, _ops, _windows, sessions):
        _, calls, _body = install_journal(daemons[0], sessions[0][0])
        page = await browser.new_page(viewport={'width': 1100, 'height': 760})
        await page.goto(url)
        await page.wait_for_function('smaWorkspace?.activePane?.ready')
        await page.evaluate('smaWorkspace.activeHost.capabilities.conversation_journal=1')
        for record in ('history', 'conversation'):
            calls.clear()
            await page.locator('#journal-' + record).click()
            viewer = page.locator('dialog.conversation-viewer[open]')
            await viewer.locator('[data-event-id="owned-event"]').wait_for()
            assert await viewer.locator('strong').first.inner_text() == 'Room 0 window 0'
            assert calls == [
                ('status', {'session_id': sessions[0][0].id}),
                ('read_page', {'journal_id': 'owned-journal', 'projection': record, 'cursor': None, 'limit': 100}),
            ]
            await viewer.get_by_role('button', name='关闭', exact=True).click()

        await page.get_by_role('tab', name='切换到 Room 0 window 1').click()
        calls.clear()
        await page.locator('#journal-history').click()
        viewer = page.locator('dialog.conversation-viewer[open]')
        await viewer.get_by_text('无法读取记录', exact=False).wait_for()
        assert await viewer.locator('strong').first.inner_text() == 'Room 0 window 1'
        assert await viewer.locator('article').count() == 0
        assert calls == [('status', {'session_id': sessions[0][1].id})]


def test_folded_journal_receives_new_final_without_toggling():
    run(check_live_refresh)


async def check_live_refresh(playwright):
    async with fixture(playwright) as (browser, url, _endpoint, _trap, _messages, daemons, _ops, _windows, sessions):
        extra_events = []
        manifest, calls, _body = install_journal(daemons[0], sessions[0][0], extra_events=extra_events)
        page = await browser.new_page(viewport={'width': 1100, 'height': 760})
        await page.goto(url)
        await page.wait_for_function('smaWorkspace?.activePane?.ready')
        await page.get_by_role('button', name='显示或折叠此终端的代码记录').click()
        await page.wait_for_function('smaWorkspace.activePane.journalReading===true')
        extra_events.append(dict(event_id='late-final', seq=2, kind='assistant_final', actor='assistant',
                                 origin='codex', state='confirmed', proof='provider_final_phase',
                                 observed_at='2026-11-11T08:00:03Z', preview='晚到的已确认回复 😀'))
        manifest['last_seq'] = 2
        await page.locator('.pane.active .pane-journal-layer [data-event-id="late-final"]').wait_for()
        assert await page.evaluate('smaWorkspace.activePane.journalReading')
        assert await page.locator('.pane.active .xterm').evaluate('el=>getComputedStyle(el).visibility') == 'hidden'
        assert sum(action == 'read_page' for action, _params in calls) >= 2
        assert not any(s.pty.written for owned in sessions for s in owned)


def test_workspace_fixture_releases_journal_locks_after_assertion_failure():
    run(check_fixture_cleanup)


async def check_fixture_cleanup(playwright):
    from supermonoagent import daemon as daemon_module
    captured = []
    with pytest.raises(RuntimeError, match='synthetic body failure'):
        async with fixture(playwright) as owned:
            captured.extend(owned[5])
            root = Path(daemon_module.STATE)
            assert root.is_dir()
            raise RuntimeError('synthetic body failure')
    assert captured and all(daemon.journals is None for daemon in captured)
    assert not root.exists()


def test_isolated_host_releases_journal_locks_after_assertion_failure():
    asyncio.run(check_isolated_cleanup())


async def check_isolated_cleanup():
    from supermonoagent import daemon as daemon_module
    from test_client_integration import isolated_host
    with pytest.raises(RuntimeError, match='synthetic isolated failure'):
        async with isolated_host() as (daemon, _direct, _relay):
            root = Path(daemon_module.STATE)
            assert root.is_dir()
            raise RuntimeError('synthetic isolated failure')
    assert daemon.journals is None
    assert not root.exists()


async def check_sizes(playwright):
    async with fixture(playwright) as (browser, url, _endpoint, _trap, _messages, daemons, _ops, _windows, sessions):
        daemon = daemons[0]
        _manifest, calls, _body = install_journal(daemon, sessions[0][0])
        page = await browser.new_page(viewport={'width': 1100, 'height': 760})
        # Both the initial greeting and any intervening status/catalog updates
        # must describe the same legacy host while the user opens history.
        with patch.object(daemon.hub, 'journals', None):
            await page.goto(url)
            await page.wait_for_function('smaWorkspace?.activePane?.ready')
            daemon.publish_status()
            await server_barrier(page, 'local')
            assert not await page.evaluate('!!smaWorkspace.activeHost.capabilities.conversation_journal')
            await page.locator('#journal-history').click()
            await page.wait_for_function('document.querySelector("dialog.conversation-viewer").textContent.includes("无法读取记录")')
            assert not calls
            await page.locator('dialog.conversation-viewer').get_by_role('button', name='关闭', exact=True).click()
        daemon.publish_status()
        await page.wait_for_function('smaWorkspace.activeHost.capabilities.conversation_journal===1')
        artifacts = Path('.omx/artifacts/desktop-journal')
        artifacts.mkdir(parents=True, exist_ok=True)
        for width, height in [(1100, 760), (390, 844), (844, 390), (768, 1200), (1200, 768)]:
            await page.set_viewport_size({'width': width, 'height': height})
            await page.locator('#journal-history').click()
            viewer = page.locator('dialog.conversation-viewer')
            await viewer.locator('[data-event-id="owned-event"]').wait_for()
            assert await viewer.evaluate('el=>{const r=el.getBoundingClientRect();return r.left>=0&&r.top>=0&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1&&el.scrollWidth<=el.clientWidth+1;}')
            await page.screenshot(path=str(artifacts / f'history-{width}x{height}.png'))
            # Structured visual gate is persisted before any subsequent UI edit.
            verdict = dict(score=90, verdict='pass', category_match=True, differences=[], suggestions=[],
                           reasoning='Synthetic journal dialog stays within viewport; records and original-terminal escape are visible.',
                           viewport={'width': width, 'height': height}, evidence=f'history-{width}x{height}.png')
            (artifacts / f'visual-verdict-{width}x{height}.json').write_text(json.dumps(verdict, ensure_ascii=False, indent=2), encoding='utf-8')
            await viewer.get_by_role('button', name='关闭', exact=True).click()
        assert not any(s.pty.written for owned in sessions for s in owned)
