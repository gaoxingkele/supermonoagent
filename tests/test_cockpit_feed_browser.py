"""Desktop feed from an actual journal, through the local native RPC boundary."""
import asyncio
import json
from pathlib import Path
from urllib.parse import quote, urlsplit

from websockets.asyncio.server import serve

from supermonoagent import cockpit_feed_native
from supermonoagent.conversation_sources import private_file
from supermonoagent.frontend import Frontend
from test_client_integration import isolated_host
from test_coordinator_service import FakeProvider
from test_managed_conversation import FakeDriver
from test_workspace_profile_rooms import EDGE, fixture, run


class FinalReplyDriver(FakeDriver):
    async def submit(self, submission):
        await super().submit(submission)
        await self.emit(dict(
            kind='settled', submission_id=submission['submission_id'],
            user_message_uuid=submission['user_message_uuid'], provider_root_id='root',
            provider_turn_id='turn', outcome='completed', finals=[dict(
                provider_record_id='new-record', text='Verified reply from the new recording window',
                proof={'kind': 'provider_final_phase', 'phase': 'final_answer', 'terminal_status': 'completed'},
            )],
        ))


def test_desktop_feed_real_journal_and_preserved_bottom_tools(tmp_path, monkeypatch):
    fake = FakeProvider()
    fake.release.set()
    wait = fake.release.wait
    monkeypatch.setattr(fake.release, 'wait', lambda _: wait(12))
    project = tmp_path / 'project'
    project.mkdir()
    monkeypatch.setattr('supermonoagent.gemini_api.GeminiApiProvider', lambda **_: fake)
    run(lambda browser: verify(browser, monkeypatch, tmp_path, project, fake))


def test_desktop_feed_opens_an_explicit_secondary_loopback_workspace(tmp_path, monkeypatch):
    run(lambda browser: verify_local_workspaces(browser, monkeypatch, tmp_path))


def test_closed_feed_window_opens_exact_read_only_conversation():
    run(verify_closed_feed_window)


async def verify_closed_feed_window(playwright):
    from playwright.async_api import expect

    condition = {'kind': 'assistant_final', 'state': 'confirmed', 'proof': 'provider_terminal_result'}
    async with isolated_host() as (host, _, _):
        live = host.hub.open_cli(host.hub.open_window('Live terminal', owner=host.token).id, 'cmd')
        old = host.hub.open_cli(host.hub.open_window('Closed archive', owner=host.token).id, 'cmd')
        journals = host.journals.store
        journals.append_raw(old.journal_id, b'Private intermediate terminal content')
        journals.append_event(old.journal_id, condition, 'Final answer from the exact archived window')
        journals.terminal_end(old.journal_id, outcome='exited')
        host.hub.close_window(old.window_id)
        async with serve(host.handle_socket, '127.0.0.1', 0, process_request=host.serve_http) as listener:
            origin = f'http://127.0.0.1:{listener.sockets[0].getsockname()[1]}'
            def message(sid, label, text, title):
                return dict(id=label, event_id=label, kind='final', state='confirmed', text=text, read=False,
                            window=title, window_id=sid.window_id, session_id=sid.id,
                            generation=sid.process_generation, journal_id=sid.journal_id,
                            host_installation_id=journals.host_installation_id,
                            endpoint=origin.replace('http:', 'ws:')+'/ws', room='')
            messages = [
                {**message(old, 'old', 'Archived final fixture', 'Closed archive'),
                 'suggestion': {'text': 'Keep a copy of this suggestion.', 'provider': 'glm_api'}},
                {**message(old, 'wrong', 'Mismatched generation fixture', 'Closed archive'),
                 'generation': 'another-generation'},
                message(live, 'live', 'Live final fixture', 'Live terminal'),
            ]
            async with playwright.async_playwright() as runtime:
                browser = await runtime.chromium.launch(executable_path=str(EDGE))
                try:
                    page = await browser.new_page(viewport={'width': 960, 'height': 760})
                    await page.expose_function('fixtureFeed', lambda: {
                        'enabled': True, 'messages': messages,
                        'sources': [{'source_id': 'legacy-fixture', 'room': 'Archive test PC', 'status': 'unsupported'}],
                    })
                    await page.add_init_script('''window.fixtureRead=[];
                        window.pywebview={api:{cockpit_feed_snapshot:()=>fixtureFeed(),
                          cockpit_feed_read:async({id})=>{fixtureRead.push(id);return {ok:true}},
                          clipboard_write_text:async text=>{window.fixtureClipboard=text;return true}}};''')
                    await page.goto(origin+'/workspace?shell=desktop&direct=1&renderer=dom&cockpit=1#token='+quote(host.token))
                    await page.wait_for_function('() => Boolean(smaWorkspace.activePane?.ready)')
                    dock = page.locator('#cockpit-feed')
                    await dock.get_by_role('button', name='群聊设置').click()
                    await dock.locator('summary', has_text='旧版后台 1').click()
                    await expect(dock.get_by_role('list', name='群聊来源状态')).to_contain_text(
                        'Archive test PC · 旧版后台，需升级这台电脑的后台才能收取最终回复。')
                    await dock.get_by_role('button', name='群聊设置').click()
                    await dock.get_by_text('Mismatched generation fixture', exact=True).click()
                    await expect(dock.get_by_text('目标窗口暂时不可用。', exact=True)).to_be_visible()
                    assert await page.evaluate('window.fixtureRead') == []
                    archive = page.locator('dialog.conversation-viewer[open]')
                    await expect(archive).to_have_count(0)
                    await dock.get_by_text('Archived final fixture', exact=True).click()
                    await expect(archive.get_by_text('Final answer from the exact archived window', exact=True)).to_be_visible()
                    await expect(archive.get_by_text('Private intermediate terminal content')).to_have_count(0)
                    for unavailable in ('引用选中', '原始终端'):
                        await expect(archive.get_by_role('button', name=unavailable)).to_have_count(0)
                    assert await page.evaluate('smaWorkspace.activePane.raw') == live.id
                    await page.wait_for_function("window.fixtureRead.length===1")
                    assert await page.evaluate('window.fixtureRead') == ['old']
                    await archive.get_by_role('button', name='关闭').click()
                    await dock.get_by_role('button', name='复制建议并打开窗口').click()
                    await expect(archive.get_by_text('Final answer from the exact archived window', exact=True)).to_be_visible()
                    await page.wait_for_function('window.fixtureClipboard === "Keep a copy of this suggestion."')
                    await archive.get_by_role('button', name='关闭').click()
                    await dock.get_by_text('Live final fixture', exact=True).click()
                    await page.wait_for_function('id=>smaWorkspace.activePane?.raw===id && smaWorkspace.activePane.ready',
                                                 arg=live.id)
                    await expect(archive).to_have_count(0)
                    assert not live.pty.written and not old.pty.written
                finally:
                    await browser.close()


def test_desktop_chat_timeline_anchors_history_while_new_messages_arrive():
    run(verify_chat_timeline)


def test_assistant_model_switch_requires_new_preview_and_agy_launch_is_independent():
    run(verify_assistant_controls)


async def verify_assistant_controls(playwright):
    from playwright.async_api import expect

    async with fixture(playwright) as (browser, url, _, _, _, _, _, _, sessions):
        page = await browser.new_page(viewport={'width': 850, 'height': 720})
        await page.add_init_script('''(() => {
            const providers=[{provider:'deepseek_api',model:'deepseek-fixture'},
                             {provider:'glm_api',model:'glm-fixture'}];
            const agy={provider:'agy_cli',model:'CLI fixture',question_only:true};
            window.modelCalls=[];window.agyCalls=[];window.agyAvailable=false;
            window.pywebview={api:{
                cockpit_feed_snapshot:async()=>({enabled:true,messages:[],sources:[],providers,
                    question_providers:[...providers,agy]}),
                cockpit_feed_read:async()=>({ok:true}),
                cockpit_feed_suggest:async()=>({ok:false}),
                cockpit_feed_ask:async({question,provider,approve})=>{
                    modelCalls.push({provider,approve});
                    const model=[...providers,agy].find(item=>item.provider===provider);
                    return approve?{ok:true,provider:model,answer:'Fixture reply'}:
                        {ok:true,provider:model,preview:question,revision:1};
                },
                coordinator_agy_status:async()=>({available:agyAvailable}),
                open_coordinator_agy:async(...args)=>{agyCalls.push(args);return {ok:true};}
            }};
        })();''')
        await page.goto(url)
        await page.locator('#app-menu-toggle').click()
        await page.locator('#menu-cockpit-feed').click()
        dock = page.locator('#cockpit-feed')
        await dock.get_by_role('button', name='助手对话').click()
        models = dock.get_by_role('combobox', name='问答模型')
        agy = dock.get_by_role('button', name='AGY CLI')
        question = dock.get_by_role('textbox', name='询问驾驶舱助手')
        preview = dock.get_by_role('button', name='预览发送')
        confirm = dock.get_by_role('button', name='确认发送问题')
        await expect(agy).to_be_disabled()
        await expect(models).to_have_value('deepseek_api')
        await question.fill('Synthetic cockpit question.')
        await preview.click()
        await expect(confirm).to_be_visible()
        await models.select_option('glm_api')
        await expect(confirm).to_be_hidden()
        await expect(question).to_have_value('Synthetic cockpit question.')
        await dock.get_by_role('button', name='群聊设置').click()
        await expect(dock.get_by_role('combobox', name='建议模型')).to_have_value('glm_api')
        await dock.get_by_role('button', name='群聊设置').click()
        await page.evaluate('window.agyAvailable = true')
        await dock.get_by_role('button', name='窗口动态').click()
        await dock.get_by_role('button', name='助手对话').click()
        await expect(agy).to_be_enabled()
        await agy.click()
        await expect(dock.get_by_text('已打开本机 Antigravity CLI。')).to_be_visible()
        assert await page.evaluate('agyCalls') == [[]]
        assert await page.evaluate('modelCalls') == [{'provider': 'deepseek_api', 'approve': False}]
        await preview.click()
        await expect(dock.get_by_text('发送至 智谱 GLM · glm-fixture')).to_be_visible()
        await confirm.click()
        await expect(dock.get_by_role('log').get_by_text('Fixture reply', exact=True)).to_be_visible()
        assert await page.evaluate('modelCalls') == [
            {'provider': 'deepseek_api', 'approve': False},
            {'provider': 'glm_api', 'approve': False},
            {'provider': 'glm_api', 'approve': True},
        ]
        await models.select_option('agy_cli')
        await dock.get_by_role('button', name='群聊设置').click()
        suggestions = dock.get_by_role('combobox', name='建议模型')
        await expect(suggestions.locator('option[value=agy_cli]')).to_have_count(0)
        await expect(suggestions).to_have_value('glm_api')
        await suggestions.select_option('deepseek_api')
        await expect(models).to_have_value('agy_cli')
        await dock.get_by_role('button', name='群聊设置').click()
        await question.fill('Second synthetic question.')
        await preview.click()
        await expect(dock.get_by_text('发送至 Antigravity · CLI fixture')).to_be_visible()
        await confirm.click()
        await expect(dock.get_by_role('log').get_by_text('Antigravity · CLI fixture', exact=True)).to_be_visible()
        assert (await page.evaluate('modelCalls'))[-2:] == [
            {'provider': 'agy_cli', 'approve': False}, {'provider': 'agy_cli', 'approve': True}]
        assert await dock.locator('.cockpit-assistant-tools').evaluate('el => el.scrollWidth <= el.clientWidth')
        await expect(page.locator('main > footer')).to_be_visible()
        assert all(not terminal.pty.written for group in sessions for terminal in group)


async def verify_chat_timeline(browser):
    from playwright.async_api import expect

    static = Path(__file__).resolve().parents[1] / 'src/supermonoagent/static'
    async with browser.async_playwright() as runtime:
        instance = await runtime.chromium.launch(executable_path=str(EDGE))
        try:
            page = await instance.new_page(viewport={'width': 1024, 'height': 700})
            await page.set_content('''<style>body{margin:0;font:14px Segoe UI}main{display:flex;flex-direction:column;
                height:100vh;color:#ddd;background:#242424}#menu,footer{height:38px;flex:none}#stage{flex:1}</style>
                <main><div id="app-menu"></div><section id="stage"></section><footer>Terminal controls</footer></main>''')
            await page.evaluate('''() => {
                window.row = (index, seconds) => ({id:'row-'+index,event_id:'event-'+index,
                    kind:'final',machine:'Example computer',window:index<4?'Build terminal':'Research terminal',
                    host_installation_id:'host',window_id:index<4?'build':'research',session_id:index<4?'build-s':'research-s',
                    timestamp:1764662400+seconds,text:'Reply '+index+' '+('long-token-'.repeat(16)),read:index===0});
                window.reads=0;window.otherViewerUpdated=false;
                window.testFeed={enabled:true,messages:Array.from({length:20},(_,i)=>row(i,i*20)),sources:[],
                    history_epoch:'fixture-scope',history_before:'fixture-cutoff',history_sync:true,
                    providers:[{provider:'glm_api',model:'glm-fixture'}]};
                window.smaWorkspace={cockpitFeed:{initiallyOpen:true,target:()=>true,openTarget:()=>true,fit:()=>{},copy:async()=>{}}};
                window.pywebview={api:{cockpit_feed_snapshot:async()=>testFeed,cockpit_feed_read:async()=>{reads++;return {ok:true}},
                    cockpit_feed_history:async({before,epoch})=>({ok:before==='fixture-cutoff'&&epoch==='fixture-scope',
                      history_epoch:epoch,history_before:null,messages:[row(-99,-90000)]}),
                    cockpit_feed_history_updates:async({ids,epoch})=>({ok:true,history_epoch:epoch,messages:ids.map(id=>({
                      id,read:otherViewerUpdated,source_id:'fixture',endpoint:'ws://127.0.0.1:6769/ws',room:'',
                      suggestion:otherViewerUpdated?{provider:'glm_api',text:'Advice from the second viewer.'}:undefined}))}),
                    cockpit_feed_suggest:async()=>({ok:false})}};
            }''')
            await page.add_script_tag(path=str(static / 'cockpit-feed.js'))
            dock = page.locator('#cockpit-feed')
            await expect(dock.get_by_role('listitem')).to_have_count(20)
            await expect(dock.locator('.cockpit-feed-author')).to_have_count(2)
            await expect(dock.locator('.cockpit-feed-read[aria-label="已读"]')).to_have_count(1)
            await expect(dock.locator('.cockpit-feed-read[aria-label="未读"]')).to_have_count(19)
            await expect(dock.get_by_label('建议模型')).to_be_hidden()
            await dock.get_by_role('button',name='群聊设置').click()
            await expect(dock.get_by_label('建议模型')).to_be_visible()
            await dock.get_by_role('button',name='群聊设置').click()
            await expect(page.locator('main > footer')).to_be_visible()

            panel = dock.get_by_role('list',name='窗口消息')
            await expect(dock.locator('.cockpit-feed-latest')).to_be_hidden()
            middle = panel.get_by_role('listitem').filter(has_text='Reply 9 ')
            await middle.evaluate('(el) => el.scrollIntoView({block:"start"})')
            await expect(dock.get_by_role('button',name='回到最新')).to_be_visible()
            top_before = await middle.evaluate('(el) => el.getBoundingClientRect().top')
            await page.evaluate('''async () => {
                testFeed.messages=[row(-1,-86400),...testFeed.messages,row(20,400)];
                await SmaCockpitFeed.refresh();
            }''')
            await expect(dock.locator('.cockpit-feed-date')).to_have_count(2)
            newest = dock.get_by_role('button',name='2 条新消息，回到最新')
            await expect(newest).to_be_visible()
            top_after = await middle.evaluate('(el) => el.getBoundingClientRect().top')
            assert abs(top_before - top_after) <= 2
            assert await panel.evaluate('(el) => el.scrollWidth <= el.clientWidth')
            await newest.click()
            await expect(dock.locator('.cockpit-feed-latest')).to_be_hidden()
            assert await panel.evaluate('(el) => el.scrollHeight-el.scrollTop-el.clientHeight < 3')
            await panel.evaluate('(el) => el.scrollTop=0')
            previous = panel.get_by_role('listitem').filter(has_text='Reply -1 ')
            previous_top = await previous.evaluate('(el) => el.getBoundingClientRect().top')
            await dock.get_by_role('button',name='查看更早消息').click()
            await expect(panel.get_by_role('listitem').filter(has_text='Reply -99 ')).to_have_count(1)
            assert abs(previous_top - await previous.evaluate('(el) => el.getBoundingClientRect().top')) <= 2
            await expect(dock.get_by_role('button',name='查看更早消息')).to_be_hidden()
            assert await page.evaluate('reads') == 0
            await page.evaluate('''async () => {otherViewerUpdated=true;await SmaCockpitFeed.refresh();}''')
            historical = panel.get_by_role('listitem').filter(has_text='Reply -99 ')
            await expect(historical.get_by_text('Advice from the second viewer.')).to_have_count(1)
            await expect(historical.locator('.cockpit-feed-read[aria-label="已读"]')).to_have_count(1)
            assert abs(previous_top - await previous.evaluate('(el) => el.getBoundingClientRect().top')) <= 2
            assert await page.evaluate('reads') == 0
            await page.set_viewport_size({'width':1440,'height':850})
            assert await panel.evaluate('(el) => el.scrollWidth <= el.clientWidth')
        finally:
            await instance.close()


async def verify_local_workspaces(browser, monkeypatch, tmp_path):
    from playwright.async_api import expect

    async with isolated_host() as (primary, primary_ws, _):
        origin_window = primary.hub.open_window('Original fixture', owner=primary.token)
        origin_shell = primary.hub.open_cli(origin_window.id, 'cmd')
        identity = primary._add_cockpit_identity

        def legacy_identity(client, body):
            identity(client, body)
            body.pop('host_installation_id', None)

        primary._add_cockpit_identity = legacy_identity
        primary.journals.store.append_event(origin_shell.journal_id,
            {'kind': 'capture_gap', 'actor': 'system', 'origin': 'recorder', 'state': 'incomplete',
             'metadata': {'dropped_bytes': 1}})
        async with isolated_host() as (secondary, secondary_ws, _):
            second = secondary.hub.open_window('Recorded fixture', owner=secondary.token)
            shell = secondary.hub.open_cli(second.id, 'cmd')
            secondary.journals.store.append_event(shell.journal_id,
                {'kind': 'assistant_final', 'state': 'confirmed', 'proof': 'provider_terminal_result'},
                'Verified secondary window reply')
            primary_token, secondary_token = tmp_path / 'primary-token', tmp_path / 'secondary-token'
            for target, value in ((primary_token, primary.token), (secondary_token, secondary.token)):
                target.write_text(value, encoding='utf-8')
                private_file(target)
            workspaces = tmp_path / 'local-workspaces.json'
            workspaces.write_text(json.dumps([{'id': 'recorded', 'name': 'Recorded workstation',
                'port': urlsplit(secondary_ws).port, 'owner_token_file': secondary_token.name}]), encoding='utf-8')
            private_file(workspaces)
            settings = tmp_path / 'sources.json'
            settings.write_text(json.dumps([
                {'source_id': 'primary', 'endpoint': primary_ws, 'room': '', 'token_file': primary_token.name},
                {'source_id': 'recorded', 'endpoint': secondary_ws, 'room': '', 'token_file': secondary_token.name},
            ]), encoding='utf-8')
            monkeypatch.setenv('SUPERMONO_COCKPIT_SOURCES_FILE', str(settings))
            frontend = Frontend('http://' + urlsplit(primary_ws).netloc, tmp_path / 'themes.json',
                                owner_token_file=primary_token, local_workspaces_file=workspaces)
            async with isolated_host() as (collector, collector_ws, _):
                (collector.log_state_dir / 'token').write_text(collector.token, encoding='utf-8')
                monkeypatch.setenv('SUPERMONO_COCKPIT_LOCAL_STATE', str(collector.log_state_dir))
                monkeypatch.setenv('SUPERMONO_COCKPIT_PORT', str(urlsplit(collector_ws).port))
                async with serve(frontend.handler, '127.0.0.1', 0, process_request=frontend.serve_http) as listener:
                    origin = f'http://127.0.0.1:{listener.sockets[0].getsockname()[1]}'
                    async with browser.async_playwright() as runtime:
                        instance = await runtime.chromium.launch(executable_path=str(EDGE))
                        try:
                            page = await instance.new_page(viewport={'width': 1380, 'height': 800})
                            await page.expose_function('fixtureFeed', lambda action, params: asyncio.to_thread(
                                cockpit_feed_native.request, action, params))
                            await page.add_init_script("""window.pywebview={api:{
                                cockpit_feed_snapshot:()=>fixtureFeed('cockpit_feed_list',{}),
                                cockpit_feed_read:params=>fixtureFeed('cockpit_feed_read',params),
                                cockpit_feed_inspect:()=>fixtureFeed('cockpit_feed_inspect',{})
                            }};""")
                            await page.goto(origin + '/workspace?shell=desktop&direct=1&renderer=dom')
                            await page.wait_for_function('id=>smaWorkspace.activePane?.raw===id && smaWorkspace.activePane.ready',
                                                         arg=origin_shell.id)
                            row = page.locator('.workspace-host[data-host="local-workspace.recorded"]')
                            await expect(row).to_have_attribute('data-phase', 'connected')
                            await expect(row.get_by_text('Recorded workstation', exact=False)).to_be_visible()
                            await page.locator('#app-menu-toggle').click()
                            await page.locator('#menu-cockpit-feed').click()
                            old = dict(window_id=origin_window.id,session_id=origin_shell.id,
                                       generation=origin_shell.process_generation,room='',endpoint=primary_ws,
                                       host_installation_id=primary.journals.store.host_installation_id)
                            assert await page.evaluate('target=>smaWorkspace.cockpitFeed.target(target)?.id', old) == 'local'
                            assert not await page.evaluate('target=>Boolean(smaWorkspace.cockpitFeed.target(target))',
                                                           {**old, 'generation': 'wrong-generation'})
                            assert not await page.evaluate('target=>Boolean(smaWorkspace.cockpitFeed.target(target))',
                                                           {**old, 'endpoint': 'ws://127.0.0.1:1/ws'})
                            await page.get_by_role('button',name='群聊设置').click()
                            await page.get_by_role('button',name='检查记录源').click()
                            gap = page.get_by_role('button',name='为 Original fixture 新建可采集会话')
                            await expect(gap).to_be_visible(timeout=12000)
                            await gap.click()
                            dialog = page.get_by_role('dialog',name='新建对话记录模式')
                            await expect(dialog).to_be_visible(timeout=12000)
                            await dialog.get_by_role('button',name='关闭新建对话记录模式').click()
                            await page.get_by_role('button',name='收起检查').click()
                            await page.get_by_role('button',name='群聊设置').click()
                            assert set(primary.hub.sessions) == {origin_shell.id}
                            card = page.locator('#cockpit-feed').get_by_text('Verified secondary window reply', exact=True)
                            await expect(card).to_be_visible()
                            await card.click()
                            await page.wait_for_function(
                                'id=>smaWorkspace.activePane?.raw===id && smaWorkspace.activePane.ready&&'
                                'smaWorkspace.activePane.host.id==="local-workspace.recorded"', arg=shell.id)
                            assert not await page.evaluate("""target=>smaWorkspace.cockpitFeed.target(target) !== null""", {
                                'window_id': second.id, 'session_id': shell.id,
                                'generation': shell.process_generation, 'room': '',
                                'endpoint': secondary_ws, 'host_installation_id': 'wrong-scope',
                            })
                            alternate = {'window_id': second.id, 'session_id': shell.id, 'generation': shell.process_generation,
                                'room': 'offline-relay', 'endpoint': 'wss://relay.example.test/ws',
                                'host_installation_id': secondary.journals.store.host_installation_id,
                                'routes': [{'endpoint': secondary_ws, 'room': ''}]}
                            assert await page.evaluate('t=>smaWorkspace.cockpitFeed.target(t)?.id', alternate) == 'local-workspace.recorded'
                            assert not await page.evaluate('t=>Boolean(smaWorkspace.cockpitFeed.target(t))',
                                                           {**alternate, 'generation': 'another-generation'})
                            assert not shell.pty.written and not origin_shell.pty.written
                            assert await page.evaluate("""()=>Object.keys(sessionStorage).every(key=>
                                !key.includes('host-token')||!sessionStorage.getItem(key))""")
                        finally:
                            await instance.close()


async def verify(browser, monkeypatch, tmp_path, project, fake):
    from playwright.async_api import expect

    async with isolated_host() as (source, _, _):
        monkeypatch.setattr(source.journals.sources, 'list_sources', lambda *args, **kwargs: [])
        monkeypatch.setattr(source.managed, 'driver_factory', FinalReplyDriver)

        async def version_fixture(provider, _configured):
            if provider == 'codex':
                return {'provider': provider, 'state': 'available', 'version': '0.167.0'}
            return {'provider': provider, 'state': 'missing'}

        monkeypatch.setattr(source.managed, '_probe_provider', version_fixture)
        sessions = []
        for suffix in ('A', 'B'):
            window = source.hub.open_window('Fixture ' + suffix, owner=source.token)
            terminal = source.hub.open_cli(window.id, 'cmd', str(project))
            store = source.journals.store
            store.append_raw(terminal.journal_id, b'Intermediate marker')
            if suffix == 'B':
                outcome = {'kind':'turn_outcome', 'actor':'system', 'origin':'native_cli',
                           'binding_id':'fixture-binding', 'provider_thread_id':'fixture-root',
                           'provider_turn_id':'first-turn', 'state':'failed',
                           'proof':'provider_terminal_result'}
                store.append_event(terminal.journal_id, outcome, 'Private failure detail fixture')
                store.append_event(terminal.journal_id,
                    {**outcome, 'provider_turn_id':'unverified-turn','state':'interrupted','proof':'unknown'},
                    'Invalid outcome fixture')
            store.append_event(terminal.journal_id, {
                'kind': 'assistant_final', 'state': 'confirmed', 'proof': 'provider_terminal_result',
            }, 'Verified result ' + suffix)
            sessions.append(terminal)
        async with serve(source.handle_socket, '127.0.0.1', 0, process_request=source.serve_http) as listener:
            origin = f'http://127.0.0.1:{listener.sockets[0].getsockname()[1]}'
            key = tmp_path / 'source-token'
            key.write_text(source.token, encoding='utf-8')
            settings = tmp_path / 'sources.json'
            settings.write_text(json.dumps([{'source_id': 'origin', 'endpoint': origin.replace('http:', 'ws:') + '/ws',
                'room': '', 'token_file': str(key)}]), encoding='utf-8')
            for name, value in {'SUPERMONO_COCKPIT_SOURCES_FILE': str(settings), 'SUPERMONO_COORDINATOR': '1',
                    'SUPERMONO_COORDINATOR_PROJECT': str(project), 'SUPERMONO_COORDINATOR_MODEL': 'fixture',
                    'SUPERMONO_COORDINATOR_GEMINI_KEY': 'fixture-key'}.items():
                monkeypatch.setenv(name, value)
            async with isolated_host() as (feed, local, _):
                (feed.log_state_dir / 'token').write_text(feed.token, encoding='utf-8')
                monkeypatch.setenv('SUPERMONO_COCKPIT_LOCAL_STATE', str(feed.log_state_dir))
                monkeypatch.setenv('SUPERMONO_COCKPIT_PORT', str(urlsplit(local).port))
                async with browser.async_playwright() as runtime:
                    instance = await runtime.chromium.launch(executable_path=str(EDGE))
                    try:
                        page = await instance.new_page(viewport={'width': 1380, 'height': 800})
                        await page.expose_function('fixtureFeed', lambda action, params: asyncio.to_thread(
                            cockpit_feed_native.request, action, params))
                        await page.add_init_script('''window.pywebview={api:{
                            cockpit_feed_snapshot:()=>fixtureFeed('cockpit_feed_list',{}),
                            cockpit_feed_inspect:()=>fixtureFeed('cockpit_feed_inspect',{}),
                            cockpit_feed_read:params=>fixtureFeed('cockpit_feed_read',params),
                            cockpit_feed_suggest:params=>fixtureFeed('cockpit_feed_suggest',params),
                            cockpit_feed_ask:params=>fixtureFeed('cockpit_feed_ask',params),
                            cockpit_feed_ask_status:params=>fixtureFeed('cockpit_feed_ask_status',params),
                            cockpit_feed_ask_history:()=>fixtureFeed('cockpit_feed_ask_history',{}),
                            cockpit_feed_ask_clear:()=>fixtureFeed('cockpit_feed_ask_clear',{}),
                            clipboard_write_text:text=>{window.fixtureClipboard=text;return true},
                        }};''')
                        url = origin + '/workspace?shell=desktop&direct=1&renderer=dom#token=' + quote(source.token)
                        await page.goto(url)
                        await page.wait_for_function('() => Boolean(smaWorkspace.activePane?.ready)')
                        await page.locator('#app-menu-toggle').click()
                        await page.locator('#menu-cockpit-feed').click()
                        feed_dock = page.locator('#cockpit-feed')
                        await expect(feed_dock.get_by_text('Verified result A', exact=True)).to_be_visible()
                        await expect(feed_dock.get_by_text('Verified result B', exact=True)).to_be_visible()
                        await expect(feed_dock.get_by_text('Intermediate marker', exact=True)).to_have_count(0)
                        failure = feed_dock.get_by_role('listitem').filter(has_text='轮次失败')
                        await expect(failure).to_have_count(1)
                        await expect(failure.get_by_role('button',name='生成建议')).to_have_count(0)
                        await expect(feed_dock.get_by_text('轮次已中断', exact=True)).to_have_count(0)
                        await expect(feed_dock.get_by_text('Private failure detail fixture', exact=True)).to_have_count(0)
                        for control in ('terminal-composer-dock', 'terminal-composer-open', 'journal-history',
                                        'journal-conversation', 'agent-mode', 'take-control', 'renderer'):
                            await expect(page.locator('#' + control)).to_be_visible()
                        for width in (1024,850):
                            await page.set_viewport_size({'width':width,'height':720})
                            footer = page.locator('main > footer')
                            assert await footer.evaluate('(el)=>el.getBoundingClientRect().bottom <= innerHeight && el.scrollWidth<=el.clientWidth')
                            for control in ('terminal-composer-open','journal-history','journal-conversation',
                                            'agent-mode','highlight-toggle','take-control','dimensions','renderer',
                                            'effective-renderer'):
                                await expect(footer.locator('#'+control)).to_be_in_viewport(ratio=.99)
                            for control in ('agent-mode','highlight-toggle','take-control','renderer'):
                                entry=footer.locator('#'+control)
                                assert await entry.evaluate('el=>{const r=el.getBoundingClientRect();return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}')
                        await page.set_viewport_size({'width':1380,'height':800})
                        await feed_dock.get_by_role('button', name='群聊设置').click()
                        await feed_dock.get_by_role('button', name='检查记录源').click()
                        inspection = feed_dock.locator('#cockpit-feed-inspection-details')
                        await inspection.get_by_role('button', name='Fixture B · 尚未绑定记录').click()
                        await page.wait_for_function('id=>smaWorkspace.activePane?.raw===id && smaWorkspace.activePane.ready',
                                                     arg=sessions[1].id)
                        await expect(feed_dock.locator('.cockpit-feed-read[data-read]')).to_have_count(0)
                        record = inspection.locator('li').filter(has_text='Fixture A')
                        await record.get_by_role('button', name='为 Fixture A 选择记录源').click(timeout=4000)
                        picker = page.get_by_role('dialog', name='绑定对话源')
                        await expect(picker).to_be_visible()
                        await expect(picker.get_by_role('combobox', name='对话提供方')).to_be_visible()
                        assert await page.evaluate('id=>smaWorkspace.activePane?.raw===id', sessions[0].id)
                        assert source.journals.sources.status(sessions[0].journal_id)['bound'] is False
                        assert not fake.requests
                        await picker.get_by_role('button', name='关闭').click()
                        await expect(feed_dock.locator('.cockpit-feed-read[data-read]')).to_have_count(0)
                        await inspection.get_by_role('button', name='收起检查').click()
                        await feed_dock.get_by_role('button', name='群聊设置').click()
                        await feed_dock.get_by_text('Verified result A', exact=True).click()
                        await page.wait_for_function('id=>smaWorkspace.activePane?.raw===id && smaWorkspace.activePane.ready',
                                                     arg=sessions[0].id)
                        await page.wait_for_function("""() => {
                            const element=document.activeElement;
                            return element?.id==='terminal-composer-text' ||
                                Boolean(smaWorkspace.activePane?.el?.contains(element) &&
                                    element?.classList.contains('xterm-helper-textarea'));
                        }""")
                        await expect(feed_dock.locator('.cockpit-feed-read[data-read]')).to_have_count(1)
                        card = feed_dock.get_by_role('listitem').filter(has_text='Verified result B')
                        await card.get_by_role('button', name='生成建议').click()
                        confirm = card.get_by_role('button', name='确认发送给模型')
                        await expect(confirm).to_be_visible()
                        assert not fake.requests
                        await confirm.click()
                        await expect(card.get_by_role('button', name='复制建议并打开窗口')).to_be_visible()
                        await page.reload()
                        await page.wait_for_function('() => Boolean(smaWorkspace.activePane?.ready)')
                        await page.locator('#app-menu-toggle').click()
                        await page.locator('#menu-cockpit-feed').click()
                        await expect(card.get_by_text('建议 · synthetic · fixture', exact=True)).to_be_visible()
                        await expect(card.get_by_text('Synthetic result.', exact=True)).to_be_visible()
                        await card.get_by_role('button', name='复制建议并打开窗口').click()
                        await page.wait_for_function('id=>smaWorkspace.activePane?.raw===id && window.fixtureClipboard==="Synthetic result."',
                                                     arg=sessions[1].id)
                        assert len(fake.requests) == 1
                        assert all(not terminal.pty.written for terminal in sessions)
                        await feed_dock.get_by_role('button', name='群聊设置').click()
                        await feed_dock.get_by_role('button', name='检查记录源').click()
                        await record.get_by_role('button', name='为 Fixture A 选择记录源').click()
                        new_record = picker.get_by_role('button', name='新建可采集会话')
                        await new_record.click(timeout=4000)
                        create = page.get_by_role('dialog', name='新建对话记录模式')
                        await expect(create).to_be_visible()
                        assert set(source.hub.sessions) == {terminal.id for terminal in sessions}
                        await create.get_by_role('button', name='关闭新建对话记录模式').click()
                        await expect(create).to_have_count(0)
                        await record.get_by_role('button', name='为 Fixture A 选择记录源').click()
                        await new_record.click()
                        await create.get_by_role('button', name='新建 codex 对话记录模式').click()
                        await feed_dock.get_by_role('button', name='群聊设置').click()
                        await page.wait_for_function('smaWorkspace.activePane?.managedController?.snapshot().canSubmit')
                        assert len(source.hub.sessions) == 3
                        assert all(source.hub.sessions[terminal.id] is terminal for terminal in sessions)
                        assert not source.journals.sources.status(sessions[0].journal_id)['bound']
                        await page.locator('#terminal-composer-open').click()
                        await page.locator('#terminal-composer-text').fill('Synthetic explicit managed request')
                        await page.locator('#terminal-composer-insert').click()
                        await page.locator('#terminal-composer-close').click()
                        reply = feed_dock.get_by_text('Verified reply from the new recording window', exact=True)
                        await expect(reply).to_have_count(1, timeout=18000)
                        await failure.get_by_text('轮次失败', exact=True).click()
                        await page.wait_for_function('id=>smaWorkspace.activePane?.raw===id && smaWorkspace.activePane.ready',
                                                     arg=sessions[1].id)
                        await expect(failure.locator('.cockpit-feed-read[data-read]')).to_have_count(1)
                        assert all(not terminal.pty.written for terminal in sessions)
                        await feed_dock.get_by_role('button',name='助手对话').click()
                        question = feed_dock.get_by_role('textbox',name='询问驾驶舱助手')
                        await question.fill('What should I check next?')
                        await feed_dock.get_by_role('button',name='预览发送').click()
                        await expect(feed_dock.get_by_role('button',name='确认发送问题')).to_be_visible()
                        assert len(fake.requests)==1
                        await feed_dock.get_by_role('button',name='确认发送问题').click()
                        log=feed_dock.get_by_role('log',name='问答记录')
                        await expect(log.get_by_text('Synthetic result.',exact=True)).to_have_count(1)
                        assert len(fake.requests)==2 and fake.requests[-1]['evidence']==[]
                        await question.fill('What was my first question?')
                        await feed_dock.get_by_role('button',name='预览发送').click()
                        await expect(feed_dock.locator('.cockpit-assistant-review')).to_contain_text('What should I check next?')
                        await feed_dock.get_by_role('button',name='确认发送问题').click()
                        await expect(log.get_by_text('Synthetic result.',exact=True)).to_have_count(2)
                        assert len(fake.requests)==3 and 'What should I check next?' in fake.requests[-1]['question']
                        fake.release.clear()
                        await question.fill('Keep this question if I reload.')
                        await feed_dock.get_by_role('button',name='预览发送').click()
                        await feed_dock.get_by_role('button',name='确认发送问题').click()
                        async with asyncio.timeout(8):
                            while len(fake.requests)<4:
                                await asyncio.sleep(.05)
                        await page.reload()
                        await page.wait_for_function('() => Boolean(smaWorkspace.activePane?.ready)')
                        await page.locator('#app-menu-toggle').click()
                        await page.locator('#menu-cockpit-feed').click()
                        await feed_dock.get_by_role('button',name='助手对话').click()
                        await expect(question).to_have_value('Keep this question if I reload.')
                        await expect(feed_dock.get_by_role('button',name='预览发送')).to_be_disabled()
                        await expect(feed_dock.get_by_role('button',name='检查回复')).to_be_visible()
                        await expect(log.get_by_text('Synthetic result.',exact=True)).to_have_count(2)
                        fake.release.set()
                        await expect(log.get_by_text('Synthetic result.',exact=True)).to_have_count(3,timeout=12000)
                        await expect(log.get_by_text('Keep this question if I reload.',exact=True)).to_have_count(1)
                        assert len(fake.requests)==4
                        clear = feed_dock.get_by_role('button',name='清空记录')
                        await clear.click()
                        await feed_dock.get_by_role('button',name='取消清空').click()
                        await expect(log.get_by_text('Synthetic result.',exact=True)).to_have_count(3)
                        await clear.click()
                        await feed_dock.get_by_role('button',name='确认清空').click()
                        await expect(log.get_by_text('Synthetic result.',exact=True)).to_have_count(0)
                        stored = await asyncio.to_thread(cockpit_feed_native.request,'cockpit_feed_ask_history',{})
                        assert stored['ok'] and not stored['turns'] and len(fake.requests)==4
                        await feed_dock.get_by_role('button',name='窗口动态').click()
                        await expect(feed_dock.get_by_text('Verified result B',exact=True)).to_be_visible()
                        for content in ('Verified result A', 'Verified result B'):
                            await feed_dock.get_by_role('listitem').filter(has_text=content).get_by_role(
                                'button', name='引用到助手').click()
                            if content.endswith(' A'):
                                await feed_dock.get_by_role('button', name='窗口动态').click()
                        references = feed_dock.get_by_role('list', name='引用的群聊消息')
                        await expect(references.get_by_role('listitem')).to_have_count(2)
                        await question.fill('Compare these two terminal results.')
                        await feed_dock.get_by_role('button', name='预览发送').click()
                        approved_preview = feed_dock.locator('.cockpit-assistant-review')
                        await expect(approved_preview).to_contain_text('Verified result A')
                        await expect(approved_preview).to_contain_text('Verified result B')
                        assert len(fake.requests) == 4
                        await feed_dock.get_by_role('button', name='确认发送问题').click()
                        await expect(log.get_by_text('Synthetic result.', exact=True)).to_be_visible()
                        assert len(fake.requests) == 5 and fake.requests[-1]['evidence'] == []
                        assert all(item in fake.requests[-1]['question'] for item in (
                            'Compare these two terminal results.', 'Verified result A', 'Verified result B'))
                        await expect(references).to_be_hidden()
                        stored = await asyncio.to_thread(cockpit_feed_native.request, 'cockpit_feed_ask_history', {})
                        assert [row['question'] for row in stored['turns']] == ['Compare these two terminal results.']
                        assert all(not terminal.pty.written for terminal in sessions)
                    finally:
                        await instance.close()
