"""Exercise the shared Bot dialog with a captured, isolated request adapter."""
from pathlib import Path

import pytest

from test_workspace_profile_rooms import EDGE, run


MODULE = Path(__file__).resolve().parents[1] / 'src/supermonoagent/static/bots.js'


@pytest.mark.parametrize(('width', 'with_context'), [(1200, False), (360, True)], ids=['legacy-desktop', 'reviewed-narrow'])
def test_bot_dialog_requires_an_explicit_start_and_retries_the_original_nonce(width, with_context):
    run(lambda playwright: check_dialog(playwright, width, with_context))


async def check_dialog(playwright, width, with_context):
    from playwright.async_api import expect

    async with playwright.async_playwright() as runtime:
        browser = await runtime.chromium.launch(executable_path=str(EDGE))
        try:
            page = await browser.new_page(viewport={'width': width, 'height': 680})
            page_errors = []
            page.on('pageerror', lambda error: page_errors.append(str(error)))
            await page.set_content('<!doctype html><meta charset="utf-8">')
            await page.add_script_tag(path=MODULE)
            await page.evaluate(r'''(withContext) => {
                const fullTask = '任务正文 <img src=x onerror=alert(1)>\n第二行';
                const git = {status: ' M file', diff: '+<img src=x onerror=alert(1)>'};
                const bot = {bot_id:'bot-1',name:'测试 Bot',repo:'D:/fixture',provider:'codex'};
                const task = {work_item_id:'task-1',bot_id:bot.bot_id,title:'检查任务',status:'awaiting_approval'};
                const context = {revision:'a'.repeat(64),soul:'身份 <img src=x onerror=alert(1)>',memory:'项目事实'};
                const fullItem = () => ({...task,task:fullTask,...(withContext?{bot_context:context}:{})});
                const worker = {worker_id:'worker-1',work_item_id:task.work_item_id,status:'running',
                    controller_owner:'bot',window_id:'window',session_id:'session',process_generation:'generation',
                    worktree_path:'D:/worker',branch:'bot/worker',base_commit:'abc'};
                const unverifiable = {worker_id:'older-worker',status:'unverifiable'};
                let bots = [], tasks = [], workers = [unverifiable], firstStart = true;
                Object.assign(window,{fullTask,worker,requests:[],opened:[],live:true});
                window.openTestBots = scope => {
                    const live = () => window.live;
                    window.SmaBots.open({retryScope:scope,current:live,openSession:async exact=>{
                        window.opened.push(exact);
                        return true;
                    },request:async(action,params)=>{
                        window.requests.push({action,params});
                        switch(action){
                            case 'list': return {bots,work_items:tasks,workers,dialogue_supported:withContext};
                            case 'create_bot': bots=[bot];return {bot};
                            case 'propose': tasks=[task];return {work_item:fullItem()};
                            case 'start':
                                task.status='running';
                                workers=[worker,unverifiable];
                                if(firstStart){
                                    firstStart=false;
                                    await new Promise(resolve=>{window.finishStart=resolve;});
                                    throw Object.assign(Error('unconfirmed'),{code:'timeout'});
                                }
                                return {worker};
                            case 'take_control': worker.controller_owner='user';return {worker};
                            case 'relinquish': worker.controller_owner='bot';return {worker};
                            case 'inspect':
                                return params.work_item_id?{work_item:fullItem()}:{worker,git};
                            case 'dialogue':
                                return {work_item:fullItem(),worker_status:'completed',next_cursor:params.cursor?null:'page-2',
                                  messages:[{kind:params.cursor?'user_input':'assistant_final',truncated:false,
                                    preview:params.cursor?'后续用户输入':'已完成 <img src=x onerror=alert(1)>'}]};
                            default:throw Error(action);
                        }
                    }});
                };
                window.openTestBots('host-a');
            }''', with_context)
            dialog = page.get_by_role('dialog', name='本地 Bot 与 Worker')
            status = dialog.get_by_role('status')
            await dialog.get_by_text('无法核实进程', exact=False).wait_for()
            assert await dialog.evaluate('(node) => node.scrollWidth <= node.clientWidth')
            await dialog.locator('summary').filter(has_text='创建 Bot').click()
            await dialog.get_by_label('Bot 名称').fill('测试 Bot')
            await dialog.get_by_label('电脑上的 Git 仓库根目录').fill('D:/fixture')
            await dialog.get_by_role('button', name='创建 Bot', exact=True).click()
            await dialog.get_by_role('button', name='为此 Bot 提交任务').click()
            await dialog.get_by_label('任务标题').fill('检查任务')
            await dialog.get_by_label('任务内容').fill(await page.evaluate('fullTask'))
            await dialog.get_by_role('button', name='提交任务', exact=True).click()
            await dialog.get_by_role('button', name='核对并批准').click()
            approval = dialog.get_by_role('button', name='批准并启动 Worker')
            await approval.wait_for()
            assert await dialog.locator('pre').first.text_content() == await page.evaluate('fullTask')
            if with_context:
                await dialog.get_by_text('SOUL.md', exact=True).wait_for()
                await dialog.get_by_text('项目事实', exact=True).wait_for()
            assert await dialog.locator('img').count() == 0
            assert await page.evaluate("requests.filter(({action})=>action==='start')") == []
            await approval.click()
            starts = "requests.filter(({action})=>action==='start').map(({params})=>params)"
            await dialog.get_by_role('button', name='批准并启动 Worker', include_hidden=True).evaluate('(button)=>button.click()')
            original, = await page.evaluate(starts)
            await page.evaluate('finishStart()')
            await expect(status).to_contain_text('尚未收到确认')
            assert original['approved'] is True and original['work_item_id'] == 'task-1'
            assert len(original['nonce']) >= 32
            assert original.get('context_revision') == ('a' * 64 if with_context else None)
            proposal, = await page.evaluate("requests.filter(({action})=>action==='propose')")
            assert proposal['params']['task'] == await page.evaluate('fullTask')
            await dialog.get_by_role('button', name='关闭').click()
            await page.evaluate("openTestBots('other-host')")
            await dialog.get_by_text('运行中 · Bot 控制', exact=True).wait_for()
            assert not await dialog.get_by_role('button', name='重试原请求').is_visible()
            await dialog.get_by_role('button', name='关闭').click()
            await page.evaluate("openTestBots('host-a')")
            await dialog.get_by_role('button', name='重试原请求').click()
            await dialog.get_by_role('button', name='接管 Worker').click()
            assert await page.evaluate(starts) == [original, original]
            await dialog.get_by_role('button', name='交还 Bot').click()
            if with_context:
                await dialog.get_by_role('button', name='查看任务对话').click()
                await dialog.get_by_text('Worker · 已确认答复', exact=True).wait_for()
                await dialog.get_by_role('button', name='读取后续对话').click()
                await dialog.get_by_text('后续用户输入', exact=True).wait_for()
                assert await dialog.locator('img').count() == 0
                assert await page.evaluate(starts) == [original, original]
            worker_card = dialog.locator('article').filter(has_text='Bot 控制')
            await worker_card.get_by_role('button', name='检查工作树').click()
            await dialog.get_by_text('Git diff', exact=True).wait_for()
            assert await dialog.locator('pre').last.text_content() == '+<img src=x onerror=alert(1)>'
            assert await dialog.locator('img').count() == 0
            await page.evaluate('window.live=false')
            await worker_card.get_by_role('button', name='打开 Worker 会话').click()
            await dialog.wait_for(state='detached')
            assert await page.evaluate('opened') == []
            await page.evaluate("window.live=true;openTestBots('host-a')")
            await worker_card.get_by_role('button', name='打开 Worker 会话').click()
            await dialog.wait_for(state='detached')
            assert await page.evaluate('opened') == [await page.evaluate('worker')]
            assert page_errors == []
        finally:
            await browser.close()
