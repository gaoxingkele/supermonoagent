import json

import pytest

from supermonoagent.mylib_assistant import SkillIndex


def library(tmp_path):
    (tmp_path / "skill-runtime").mkdir()
    folder = tmp_path / "skills" / "review"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: review\ndescription: 检查专利说明书 patent review\n---\n", encoding="utf-8")
    (tmp_path / "skill-runtime" / "manifest.json").write_text(json.dumps({"skills": [
        {"source": "../skills/review"}, {"source": "../skills/review"},
        {"source": "../../outside"}]}), encoding="utf-8")
    return SkillIndex(tmp_path)


def test_curated_matching_and_no_unrelated_recommendations(tmp_path):
    index = library(tmp_path)
    assert index.recommend("专利说明书")['skills'][0]['name'] == "review"
    assert index.recommend("PATENT")['indexed'] == 1
    assert index.recommend("network disconnect")['skills'] == []


def test_missing_library_is_available_as_empty(tmp_path):
    result = SkillIndex(tmp_path / "missing").recommend("test")
    assert result == {"mode": "local-keywords", "skills": [], "indexed": 0, "available": False, "evolution": []}


def test_external_source_rejected(tmp_path):
    index = library(tmp_path)
    with pytest.raises(ValueError):
        index._read("../outside/SKILL.md")


def test_evolution_suggestion_requires_observed_failures_not_prose(tmp_path):
    index = library(tmp_path)
    assert not index.recommend('There are no errors.\n0 failed\n0 failed')['evolution']
    assert not index.recommend('ValueError: one observation')['evolution']
    result = index.recommend('ValueError: failed\nError running remote compact task: Connection failed')['evolution']
    assert len(result) == 1 and result[0]['observed_lines'] == 2
    assert result[0]['status'] == 'unverified'
    assert len(result[0]['evidence']) == 2


@pytest.mark.parametrize("context,limit", [(None, 5), ("x" * 32769, 5), ("x", 0), ("x", True)],
                         ids=["not-text", "oversize", "zero-limit", "bool-limit"])
def test_request_bounds(tmp_path, context, limit):
    with pytest.raises(ValueError):
        library(tmp_path).recommend(context, limit)


def test_native_bridge_rejects_navigation_before_library_access(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from supermonoagent import cockpit_feed_native, coordinator_agy, desktop_direct_preferences
    from supermonoagent.desktop_assistant import DesktopAssistant

    class Event:
        def __iadd__(self, callback):
            self.callback = callback
            return self

    exposed, scripts = [], []
    original = "http://127.0.0.1:6771/workspace?native_window=fixture"
    current = [original]
    window = SimpleNamespace(expose=lambda *methods: exposed.extend(methods), run_js=scripts.append,
        get_current_url=lambda: current[0], events=SimpleNamespace(loaded=Event(), closed=Event()))
    library(tmp_path)
    preferences_path = tmp_path / 'assistant-preferences.json'
    assistant = DesktopAssistant(window, original, tmp_path, preferences_path=preferences_path)
    native_calls = {
        'coordinator_agy_status': (), 'open_coordinator_agy': (),
        'direct_host_settings': (), 'direct_host_save': ({'enabled': True},),
        'cockpit_feed_snapshot': (), 'cockpit_feed_history': ({},), 'cockpit_feed_history_updates': ({},),
        'cockpit_feed_ask': ({},), 'cockpit_feed_ask_status': ({},),
        'cockpit_feed_ask_history': (), 'cockpit_feed_ask_clear': (),
        'cockpit_feed_enroll_source': ({},), 'cockpit_feed_remove_source': ({},),
        'workspace_connections_load': (), 'workspace_connections_update': ({},),
        'cockpit_feed_inspect': (), 'cockpit_feed_read': ({},), 'cockpit_feed_suggest': ({},),
        'cockpit_feed_set_automatic': ({},),
    }
    bridge_names = {
        'recommend_skills', 'get_assistant_preferences', 'save_assistant_preferences',
        'set_assistant_api_key', 'assistant_chat', 'cancel_assistant_chat', 'read_assistant_skill',
        'library_status', 'pull_library', 'commit_library_preview', 'commit_library',
        'run_library_evolution', 'apply_library_evolution', 'cockpit_library_search', 'cockpit_library_read',
    } | native_calls.keys()
    assert len(exposed) == len(bridge_names)
    assert set(exposed) == {getattr(assistant, name) for name in bridge_names}

    calls = []

    def fixture_reply(*args, **kwargs):
        calls.append((args, kwargs))
        return {'ok': True}

    monkeypatch.setattr(coordinator_agy, 'installed_cli', fixture_reply)
    monkeypatch.setattr(coordinator_agy, 'launch_cli', fixture_reply)
    monkeypatch.setattr(desktop_direct_preferences, 'settings', fixture_reply)
    monkeypatch.setattr(desktop_direct_preferences, 'save', fixture_reply)
    monkeypatch.setattr(cockpit_feed_native, 'request', fixture_reply)
    monkeypatch.setattr(assistant._workspace_connections, 'load', fixture_reply)
    monkeypatch.setattr(assistant._workspace_connections, 'update', fixture_reply)
    for name, args in native_calls.items():
        assert getattr(assistant, name)(*args) == (
            {'available': True} if name == 'coordinator_agy_status' else {'ok': True})
    assert len(calls) == len(native_calls) + 1  # Opening AGY first checks the executable.
    calls.clear()

    def assert_native_denied():
        for name, args in native_calls.items():
            if name == 'coordinator_agy_status':
                expected = {'available': False}
            else:
                expected = {'ok': False, 'error': 'agy_unavailable' if name == 'open_coordinator_agy' else 'permission_denied'}
            assert getattr(assistant, name)(*args) == expected
        assert not calls

    assert assistant.get_assistant_preferences()['status'] == 'default'
    assert not preferences_path.exists()
    assistant._loaded()
    assert len(scripts) == 1

    assert assistant.recommend_skills("patent")["indexed"] == 1
    page = assistant.cockpit_library_search("patent")
    assert page['root'] == str(tmp_path) and page['total'] == 1
    assert '专利' in assistant.cockpit_library_read(page['skills'][0]['id'], page['revision'])['text']
    for unsafe in ["https://example.com/workspace?native_window=fixture",
                   "http://127.0.0.1:6772/workspace?native_window=fixture",
                   "http://127.0.0.1:6771/?native_window=fixture"]:
        current[0] = unsafe
        with pytest.raises(ValueError):
            assistant.recommend_skills("patent")
        with pytest.raises(ValueError):
            assistant.cockpit_library_search("patent")
        with pytest.raises(ValueError):
            assistant.cockpit_library_read(page['skills'][0]['id'], page['revision'])
        with pytest.raises(ValueError):
            assistant.get_assistant_preferences()
        with pytest.raises(ValueError):
            assistant.save_assistant_preferences({})
        for action in (lambda: assistant.set_assistant_api_key('fixture'), lambda: assistant.assistant_chat({'question': 'no'}), assistant.cancel_assistant_chat):
            with pytest.raises(ValueError):
                action()
        assert_native_denied()
        assistant._loaded()
    assert len(scripts) == 1

    for query in ('', '?native_window=other', '?native_window=fixture&native_window=forged'):
        current[0] = 'http://127.0.0.1:6771/workspace' + query
        assert_native_denied()

    def after_navigation(*args):
        current[0] = original.replace('fixture', 'other')
        return {'ok': True, 'private': 'must-not-return'}

    for target, name, read in (
        (desktop_direct_preferences, 'settings', assistant.direct_host_settings),
        (cockpit_feed_native, 'request', assistant.cockpit_feed_snapshot),
        (assistant._workspace_connections, 'load', assistant.workspace_connections_load),
    ):
        current[0] = original
        monkeypatch.setattr(target, name, after_navigation)
        assert read() == {'ok': False, 'error': 'permission_denied'}


def test_native_skill_preview_rechecks_navigation_and_close(tmp_path):
    from types import SimpleNamespace
    from supermonoagent.desktop_assistant import DesktopAssistant

    class Event:
        def __iadd__(self, callback):
            return self

    current = ['http://127.0.0.1:6771/workspace']
    window = SimpleNamespace(expose=lambda *_: None, run_js=lambda _: None,
        get_current_url=lambda: current[0], events=SimpleNamespace(loaded=Event(), closed=Event()))
    assistant = DesktopAssistant(window, current[0], tmp_path, preferences_path=tmp_path / 'prefs.json')
    calls = []
    def read(request):
        calls.append(request)
        current[0] = 'https://other.invalid/workspace'
        return {'text': 'PRIVATE_LATE_RESPONSE'}
    assistant._index = SimpleNamespace(read_skill=read, close=lambda: calls.append('closed'))
    request = {'skill_id': 'a' * 64, 'revision': 'b' * 40}
    with pytest.raises(ValueError, match='page changed'):
        assistant.read_assistant_skill(request)
    with pytest.raises(ValueError, match='unavailable'):
        assistant.read_assistant_skill(request)
    assert calls == [request]
    current[0] = 'http://127.0.0.1:6771/workspace'
    assistant._close()
    assert calls == [request, 'closed']
    with pytest.raises(ValueError, match='unavailable'):
        assistant.read_assistant_skill(request)
