"""Owner-scoped Worker control across the real desktop and relay WebSockets."""
import asyncio
import json
from pathlib import Path
import subprocess

import pytest
from websockets.asyncio.client import connect

from supermonoagent.protocol import OP_HELLO, OP_HELLO_OK, OP_JOURNAL, pack_json
from test_client_integration import isolated_host, receive_op
from test_managed_conversation import FakeDriver


def _git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], text=True,
                          capture_output=True, check=True, timeout=10).stdout.strip()


async def _hello(socket, token, *, relay, workers):
    if relay:
        await socket.send(json.dumps(dict(op='phone', code='local-test', token=token, reliable=True)))
        assert json.loads(await socket.recv())['op'] == 'ready'
    await socket.send(pack_json(OP_HELLO,
        dict(token=token, multiplex=True, reliable=True, conversation_journal=1,
             managed_conversation=1, bots=workers, workers=workers)))
    return json.loads(await receive_op(socket, OP_HELLO_OK))


async def _request(socket, action, **params):
    await socket.send(pack_json(OP_JOURNAL, dict(request_id=action, action=action, params=params)))
    response = json.loads(await receive_op(socket, OP_JOURNAL, timeout=12))
    assert response['request_id'] == action
    return response


async def _rpc(socket, action, **params):
    response = await _request(socket, action, **params)
    assert response['ok'], response
    return response['result']


def _repository(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    _git(repo, 'init', '-q')
    (repo / 'sample.txt').write_text('synthetic\n', encoding='utf-8')
    _git(repo, 'add', 'sample.txt')
    _git(repo, '-c', 'user.name=Worker Fixture', '-c', 'user.email=worker@example.test',
         '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
    return repo, _git(repo, 'rev-parse', 'HEAD')


@pytest.mark.parametrize('relay', [False, True])
def test_owner_worker_approval_worktree_retry_takeover(tmp_path, relay):
    repo, base = _repository(tmp_path)

    async def run():
        async with isolated_host() as (daemon, direct, relay_url):
            drivers = []

            def factory(*args, **kwargs):
                driver = FakeDriver(*args, **kwargs)
                drivers.append(driver)
                return driver

            daemon.managed.driver_factory = factory
            url = relay_url if relay else direct
            async with connect(url) as old, connect(url) as socket, connect(url) as peer:
                legacy = await _hello(old, daemon.token, relay=relay, workers=0)
                assert 'workers' not in legacy['capabilities']
                assert not (await _request(old, 'bot_list'))['ok']
                for viewer in (socket, peer):
                    info = await _hello(viewer, daemon.token, relay=relay, workers=1)
                    assert info['capabilities']['workers'] == info['capabilities']['bots'] == 1
                bot = (await _rpc(socket, 'bot_create_bot', name='Fixture', repo=str(repo),
                                  provider='codex', nonce='new-bot'))['bot']
                if relay:
                    notes = daemon.log_state_dir / 'bots' / bot['bot_id']
                    (notes / 'SOUL.md').write_text('Review with isolated tools.', encoding='utf-8')
                work = (await _rpc(socket, 'bot_propose', bot_id=bot['bot_id'],
                                   title='Fixture', task='Review sample file', nonce='new-item'))['work_item']
                request = dict(work_item_id=work['work_item_id'], nonce='start-once')
                assert not (await _request(socket, 'bot_start', **request))['ok']
                if relay:
                    denied = await _request(socket, 'bot_start', **request, approved=True)
                    assert denied['error'] == 'context_review_required'
                    request['context_revision'] = work['bot_context']['revision']
                start, retry = await asyncio.gather(
                    _rpc(socket, 'bot_start', **request, approved=True),
                    _rpc(peer, 'bot_start', **request, approved=True))
                worker = start['worker']
                assert worker['worker_id'] == retry['worker']['worker_id']
                assert worker['base_commit'] == base
                assert Path(worker['worktree_path'], 'sample.txt').read_text().strip() == 'synthetic'
                assert _git(repo, 'status', '--porcelain') == ''
                assert _git(repo, 'worktree', 'list', '--porcelain').count('worktree ') == 2
                async with asyncio.timeout(6):
                    while not drivers or not drivers[0].sent:
                        await asyncio.sleep(.01)
                assert len(drivers) == len(drivers[0].sent) == 1
                taken = (await _rpc(socket, 'bot_take_control', worker_id=worker['worker_id'],
                                    nonce='take-once'))['worker']
                assert taken['controller_owner'] == 'user'
                inventory = await _rpc(peer, 'bot_list')
                assert len(inventory['workers']) == 1
                assert inventory['workers'][0]['controller_owner'] == 'user'
                returned = (await _rpc(peer, 'bot_relinquish', worker_id=worker['worker_id'],
                                       nonce='return-once'))['worker']
                assert returned['controller_owner'] == 'bot'
                assert len(drivers[0].sent) == 1
                if relay:
                    accepted, = drivers[0].sent
                    assert 'Review with isolated tools.' in accepted['text']
                    status = None
                    async with asyncio.timeout(6):
                        while status is None or (status.get('active_submission') or {}).get('provider_turn_id') != 'turn':
                            status = await _rpc(socket, 'managed_status', **returned['target'])
                            await asyncio.sleep(.01)
                    await drivers[0].emit(dict(kind='settled', submission_id=accepted['submission_id'],
                        user_message_uuid=accepted['user_message_uuid'], provider_root_id='root', provider_turn_id='turn',
                        outcome='completed', finals=[dict(provider_record_id='fixture-result', text='Actual Worker result',
                            proof={'kind': 'provider_final_phase', 'phase': 'final_answer', 'terminal_status': 'completed'})]))
                    assert (await _rpc(peer, 'bot_list'))['dialogue_supported'] is True
                    dialogue = await _rpc(peer, 'bot_dialogue', work_item_id=work['work_item_id'])
                    assert dialogue['work_item']['task'] == work['task']
                    assert dialogue['messages'] == [{'kind': 'assistant_final', 'preview': 'Actual Worker result',
                                                     'truncated': False}]

    asyncio.run(run())


def test_desktop_worker_menu_uses_real_daemon(tmp_path):
    from test_workspace_profile_rooms import fixture, run

    repo, _ = _repository(tmp_path)

    async def desktop(playwright):
        async with fixture(playwright) as (browser, url, _relay, _token, _clients, daemons, *_):
            drivers = []

            def factory(*args, **kwargs):
                driver = FakeDriver(*args, **kwargs)
                drivers.append(driver)
                return driver

            daemons[0].managed.driver_factory = factory
            page = await browser.new_page()
            await page.goto(url)
            await page.locator('#app-menu-toggle').click()
            await page.locator('#menu-bots').click()
            dialog = page.get_by_role('dialog', name='本地 Bot 与 Worker')
            await dialog.locator('summary').filter(has_text='创建 Bot').click()
            await dialog.get_by_label('Bot 名称').fill('Desktop fixture')
            await dialog.get_by_label('电脑上的 Git 仓库根目录').fill(str(repo))
            await dialog.get_by_role('button', name='创建 Bot', exact=True).click()
            await dialog.get_by_role('button', name='为此 Bot 提交任务').click()
            await dialog.get_by_label('任务标题').fill('Inspect fixture')
            await dialog.get_by_label('任务内容').fill('Review sample file')
            await dialog.get_by_role('button', name='提交任务', exact=True).click()
            await dialog.get_by_role('button', name='核对并批准').click()
            await dialog.get_by_role('button', name='批准并启动 Worker').wait_for()
            assert await dialog.locator('pre').text_content() == 'Review sample file'
            assert not drivers
            await dialog.get_by_role('button', name='批准并启动 Worker').click()
            try:
                await dialog.get_by_role('button', name='接管 Worker').click(timeout=10000)
            except Exception as error:
                raise AssertionError(await dialog.inner_text()) from error
            await dialog.get_by_text('用户控制', exact=False).wait_for()
            assert len(drivers) == 1
            assert _git(repo, 'worktree', 'list', '--porcelain').count('worktree ') == 2

    run(desktop)
