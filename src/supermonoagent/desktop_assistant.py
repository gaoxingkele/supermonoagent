"""Optional desktop-only assistant, isolated from terminal transport."""
from pathlib import Path
import json
from socket import gethostname
from urllib.parse import parse_qs, urlsplit

from .mylib_assistant import SkillIndex
from .assistant_preferences import AssistantPreferences, DEFAULT_LIBRARY_ROOT
from .assistant_service import AssistantService
from .mylib_local import LocalCatalog, LocalLibrary, readable_library_root
from .desktop_connections import DesktopConnections


class DesktopAssistant:
    def __init__(self, window, url, root, *, preferences_path=None, remote_client=None):
        self._window = window
        self._origin = urlsplit(url)
        self._remote_client = remote_client
        self._closed = False
        self._preferences = AssistantPreferences(preferences_path or Path.home() / '.supermonoagent' / 'assistant-preferences.json')
        self._workspace_connections = DesktopConnections(self._preferences.path.parent / 'workspace-connections')
        saved = self._preferences.get()
        self._library_root = saved['preferences']['library_root'] if saved['status'] == 'saved' else root
        self._index = SkillIndex(self._library_root)
        if remote_client is not None:
            from .central_skill_index import CentralSkillIndex
            self._index = CentralSkillIndex(self._index, remote_client)
        self._models = AssistantService(self._preferences, self._index)
        self._library = LocalLibrary(self._library_root, self._preferences.path.parent / 'mylib-local')
        self._script = ''
        window.expose(self.recommend_skills, self.get_assistant_preferences, self.save_assistant_preferences,
            self.set_assistant_api_key, self.assistant_chat, self.cancel_assistant_chat, self.read_assistant_skill,
            self.library_status, self.pull_library, self.commit_library_preview, self.commit_library,
            self.run_library_evolution, self.apply_library_evolution,
            self.cockpit_library_search, self.cockpit_library_read,
            self.coordinator_agy_status, self.open_coordinator_agy,
            self.direct_host_settings, self.direct_host_save,
            self.cockpit_feed_snapshot, self.cockpit_feed_history, self.cockpit_feed_history_updates, self.cockpit_feed_ask, self.cockpit_feed_ask_status,
            self.cockpit_feed_ask_history, self.cockpit_feed_ask_clear,
            self.cockpit_feed_enroll_source, self.cockpit_feed_remove_source,
            self.workspace_connections_load, self.workspace_connections_update,
            self.cockpit_hub_load, self.cockpit_hub_save, self.cockpit_hub_clear,
            self.cockpit_feed_inspect, self.cockpit_feed_read, self.cockpit_feed_suggest,
            self.cockpit_feed_set_automatic)
        window.events.loaded += self._loaded
        window.events.closed += self._close

    def _allowed(self):
        current = urlsplit(self._window.get_current_url() or "")
        return not self._closed and (current.scheme, current.netloc) == (self._origin.scheme, self._origin.netloc) and current.path.rstrip("/") == "/workspace"

    def _native_workspace_allowed(self):
        if not self._allowed() or self._origin.hostname not in {'127.0.0.1', '::1', 'localhost'}:
            return False
        native = parse_qs(self._origin.query).get('native_window')
        current = urlsplit(self._window.get_current_url() or '')
        return bool(native) and parse_qs(current.query).get('native_window') == native

    def coordinator_agy_status(self):
        from .coordinator_agy import installed_cli
        return {'available': self._native_workspace_allowed() and installed_cli() is not None}

    def open_coordinator_agy(self):
        from .coordinator_agy import installed_cli, launch_cli
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'agy_unavailable'}
        return launch_cli(installed_cli())

    def direct_host_settings(self):
        from .desktop_direct_preferences import settings
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        result = settings()
        return result if self._native_workspace_allowed() else {'ok': False, 'error': 'permission_denied'}

    def direct_host_save(self, params):
        from .desktop_direct_preferences import save
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        return save(params, allowed=self._native_workspace_allowed)

    def _feed_request(self, action, params):
        from .cockpit_feed_native import request
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        answer = request(action, params)
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        return answer

    def cockpit_feed_snapshot(self):
        return self._feed_request('cockpit_feed_list', {})

    def cockpit_feed_history(self, params):
        return self._feed_request('cockpit_feed_history', params)

    def cockpit_feed_history_updates(self, params):
        return self._feed_request('cockpit_feed_history_updates', params)

    def cockpit_feed_ask(self, params):
        return self._feed_request('cockpit_feed_ask', params)

    def cockpit_feed_ask_status(self, params):
        return self._feed_request('cockpit_feed_ask_status', params)

    def cockpit_feed_ask_history(self):
        return self._feed_request('cockpit_feed_ask_history', {})

    def cockpit_feed_ask_clear(self):
        return self._feed_request('cockpit_feed_ask_clear', {})

    def cockpit_feed_enroll_source(self, params):
        return self._feed_request('cockpit_feed_enroll_source', params)

    def cockpit_feed_remove_source(self, params):
        return self._feed_request('cockpit_feed_remove_source', params)

    def workspace_connections_load(self):
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        result = self._workspace_connections.load()
        return result if self._native_workspace_allowed() else {'ok': False, 'error': 'permission_denied'}

    def workspace_connections_update(self, params):
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        return self._workspace_connections.update(params)

    def _cockpit_hub_path(self):
        return self._preferences.path.parent / 'cockpit-hub.json'

    def cockpit_hub_load(self):
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        path = self._cockpit_hub_path()
        if not path.is_file():
            return {'ok': True, 'saved': False}
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            if (not isinstance(data, dict)
                    or not isinstance(data.get('endpoint'), str) or not data['endpoint'].strip()
                    or not isinstance(data.get('project'), str) or not data['project'].strip()
                    or not isinstance(data.get('token'), str) or not data['token'].strip()):
                return {'ok': True, 'saved': False}
            result = {
                'ok': True,
                'saved': True,
                'endpoint': data['endpoint'].strip(),
                'project': data['project'].strip(),
                'token': data['token'].strip(),
            }
        except (OSError, ValueError):
            return {'ok': True, 'saved': False}
        return result if self._native_workspace_allowed() else {'ok': False, 'error': 'permission_denied'}

    def cockpit_hub_save(self, params):
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        if not isinstance(params, dict):
            return {'ok': False, 'error': 'invalid_input'}
        endpoint = params.get('endpoint')
        project = params.get('project')
        token = params.get('token')
        if (not isinstance(endpoint, str) or not 0 < len(endpoint.strip()) <= 1024
                or not isinstance(project, str) or not 0 < len(project.strip()) <= 128
                or not isinstance(token, str) or not 0 < len(token.strip()) <= 8192):
            return {'ok': False, 'error': 'invalid_input'}
        path = self._cockpit_hub_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps({
                'schema': 1,
                'endpoint': endpoint.strip(),
                'project': project.strip(),
                'token': token.strip(),
            }, ensure_ascii=False, indent=2)
            path.write_text(payload, encoding='utf-8')
        except OSError:
            return {'ok': False, 'error': 'save_failed'}
        return {'ok': True}

    def cockpit_hub_clear(self):
        if not self._native_workspace_allowed():
            return {'ok': False, 'error': 'permission_denied'}
        path = self._cockpit_hub_path()
        try:
            if path.exists():
                path.unlink()
        except OSError:
            return {'ok': False, 'error': 'clear_failed'}
        return {'ok': True}

    def cockpit_feed_inspect(self):
        return self._feed_request('cockpit_feed_inspect', {})

    def cockpit_feed_read(self, params):
        return self._feed_request('cockpit_feed_read', params)

    def cockpit_feed_suggest(self, params):
        return self._feed_request('cockpit_feed_suggest', params)

    def cockpit_feed_set_automatic(self, params):
        return self._feed_request('cockpit_feed_set_automatic', params)

    def recommend_skills(self, context):
        if not self._allowed():
            raise ValueError("Assistant unavailable on this page")
        result = self._index.recommend(context)
        result['library'] = {'kind': 'local', 'root': self._library_root}
        if not self._allowed():
            raise ValueError("Assistant page changed")
        return result

    def cockpit_library_search(self, query):
        if not self._allowed():
            raise ValueError('Local library unavailable')
        path = self._library_root
        result = LocalCatalog(readable_library_root(path)).search_skills(query)
        if path != self._library_root or not self._allowed():
            raise ValueError('Local library changed')
        return {**result, 'machine': gethostname()}

    def cockpit_library_read(self, skill_id, revision):
        if not self._allowed():
            raise ValueError('Local library unavailable')
        path = self._library_root
        result = LocalCatalog(readable_library_root(path)).read_skill(skill_id, revision)
        if path != self._library_root or not self._allowed():
            raise ValueError('Local library changed')
        return result

    def read_assistant_skill(self, request):
        if not self._allowed():
            raise ValueError("Assistant unavailable on this page")
        reader = getattr(self._index, 'read_skill', None)
        if reader is None:
            raise ValueError("Local skill preview is unavailable")
        result = reader(request)
        if not self._allowed():
            raise ValueError("Assistant page changed")
        return result

    def get_assistant_preferences(self):
        if not self._allowed():
            raise ValueError('Assistant settings unavailable on this page')
        return {**self._preferences.get(), **self._models.key_status()}

    def save_assistant_preferences(self, preferences):
        if not self._allowed():
            raise ValueError('Assistant settings unavailable on this page')
        if isinstance(preferences, dict):
            previous = self._preferences.get()['preferences']['library_root']
            candidate = preferences.get('library_root', DEFAULT_LIBRARY_ROOT)
            if candidate != previous:
                preferences = {**preferences, 'library_root': str(readable_library_root(candidate))}
        result = self._models.save_preferences(preferences)
        root = result['preferences']['library_root']
        if root != self._library_root:
            self._library.close()
            close = getattr(self._index, 'close', None)
            if close is not None:
                close()
            self._library_root = root
            self._index = SkillIndex(root)
            if self._remote_client is not None:
                from .central_skill_index import CentralSkillIndex
                self._index = CentralSkillIndex(self._index, self._remote_client)
            self._models.index = self._index
            self._library = LocalLibrary(root, self._preferences.path.parent / 'mylib-local')
        return {**result, **self._models.key_status()}

    def library_status(self):
        if not self._allowed():
            raise ValueError('Library settings unavailable on this page')
        result = self._library.status()
        if not self._allowed():
            raise ValueError('Assistant page changed')
        return result

    def pull_library(self):
        if not self._allowed():
            raise ValueError('Library settings unavailable on this page')
        result = self._library.pull()
        self._index.reload()
        if not self._allowed():
            raise ValueError('Assistant page changed')
        return result

    def commit_library_preview(self):
        if not self._allowed():
            raise ValueError('Library settings unavailable on this page')
        result = self._library.commit_preview()
        if not self._allowed():
            raise ValueError('Assistant page changed')
        return result

    def commit_library(self, request):
        if not self._allowed():
            raise ValueError('Library settings unavailable on this page')
        if not isinstance(request, dict):
            raise ValueError('Invalid commit request')
        result = self._library.commit_and_push(request.get('fingerprint'), request.get('message', 'Update local skills'))
        self._index.reload()
        if not self._allowed():
            raise ValueError('Assistant page changed')
        return result

    def run_library_evolution(self, request):
        if not self._allowed():
            raise ValueError('Library evolution unavailable on this page')
        result = self._library.run_evolution(request)
        if not self._allowed():
            raise ValueError('Assistant page changed')
        return result

    def apply_library_evolution(self, request):
        if not self._allowed():
            raise ValueError('Library evolution unavailable on this page')
        if not isinstance(request, dict):
            raise ValueError('Invalid evolution request')
        result = self._library.apply_evolution(request.get('suggestion_id'))
        self._index.reload()
        if not self._allowed():
            raise ValueError('Assistant page changed')
        return result

    def set_assistant_api_key(self, key):
        if not self._allowed():
            raise ValueError('Assistant credentials unavailable on this page')
        return self._models.set_api_key(key)

    def assistant_chat(self, request):
        if not self._allowed():
            raise ValueError('Assistant unavailable on this page')
        result = self._models.chat(request)
        if not self._allowed():
            raise ValueError('Assistant page changed')
        return result

    def cancel_assistant_chat(self, request_id=None):
        if not self._allowed():
            raise ValueError('Assistant unavailable on this page')
        self._models.cancel(request_id)

    def _close(self, *_):
        self._closed = True
        self._library.close()
        close = getattr(self._index, 'close', None)
        if close is not None:
            close()
        self._models.close()

    def _loaded(self, *_):
        if self._allowed() and self._script:
            self._window.run_js(self._script)
