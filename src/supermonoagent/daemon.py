"""One process owns the consoles and phone sockets without polling terminals."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import logging
import math
import os
import secrets
import socket
import struct
import sys
import tempfile
import threading
import time
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from websockets.asyncio.server import serve

from . import web
from .security import request_allowed, tls_context, transport_options, loopback, FIRST_FRAME_S
from .accounts import Accounts
from .defaults import migrate_legacy_relay
from .hub import Hub
from .history_context import unpack_history_context, valid_stream_id
from .task_events import TaskEventStore

from .relay_stream import (
    COMPRESS_MIN_BYTES,
    is_control_lane_frame,
    pack_fanout,
)
from .protocol import (
    OP_CLOSE,
    OP_DAEMON_LOGS,
    OP_FILE_TRANSFER,
    OP_ASSISTANT_CONTEXT,
    OP_HISTORY_CONTEXT,
    OP_JOURNAL,
    OP_DIRECT_SIGNAL,
    OP_RUNTIME_EVENT,
    OP_FOCUS,
    OP_GROUP,
    OP_HELLO,
    OP_HELLO_OK,
    OP_INPUT,
    OP_INPUT_SESSION,
    OP_OPEN,
    OP_OUTPUT,
    OP_PING,
    OP_PONG,
    OP_RESIZE,
    OP_SELECT,
    OP_SESSIONS,
    OP_SUBSCRIBE,
    OP_SNAPSHOT,
    OP_TASK_EVENT,
    OP_TASK_SUBSCRIBE,
    OP_URL_OPEN,
    OP_WINDOW,
    ProtocolError,
    pack,
    pack_json,
    unpack,
    unpack_json,
)

LOGGER = logging.getLogger('supermonoagent.daemon')
LOGGER.addHandler(logging.NullHandler())
STATE = Path(os.environ.get("SUPERMONO_STATE_DIR") or Path.home() / ".supermonoagent")
# Bounded per-client output queue. Interactive UI clients stall while parsing
# multi-hundred-KB snapshot replays; the bound must outlast a replay round at
# realistic live-output rates or "reliable" clients livelock on 1013 reconnects.
QUEUE_FRAMES = 256


def _frame_priority(frame: bytes) -> int:
    if len(frame) < 5:
        return 0
    op = frame[4]
    if op in (OP_HELLO_OK, OP_SESSIONS, OP_PONG, OP_TASK_EVENT, OP_DAEMON_LOGS, OP_ASSISTANT_CONTEXT, OP_DIRECT_SIGNAL, OP_RUNTIME_EVENT):
        return 0
    if op == OP_SNAPSHOT:
        return 2
    if op == OP_HISTORY_CONTEXT:
        sep = frame.find(b'\0', 5)
        if sep != -1 and sep + 3 <= len(frame):
            meta_len = struct.unpack_from('<H', frame, sep + 1)[0]
            if b'"kind":"output"' in frame[sep + 3:sep + 3 + meta_len]:
                return 1
        return 2
    return 1


class RelayUplinkScheduler:
    """Prioritize control/live frames over bulk history and fair-share bulk across clients."""

    def __init__(self) -> None:
        self._control: deque[tuple[int, object, bytes]] = deque()
        self._live: deque[tuple[int, object, bytes]] = deque()
        self._bulk: dict[int, deque[tuple[int, object, bytes]]] = {}
        self._bulk_order: deque[int] = deque()
        self._ready = asyncio.Event()

    def put(self, phone_id: int, client: object, frame: bytes) -> None:
        prio = _frame_priority(frame)
        item = (phone_id, client, frame)
        if prio == 0:
            self._control.append(item)
        elif prio == 1 and phone_id not in self._bulk:
            self._live.append(item)
        else:
            queue = self._bulk.get(phone_id)
            if queue is None:
                queue = deque()
                self._bulk[phone_id] = queue
                self._bulk_order.append(phone_id)
            queue.append(item)
        self._ready.set()

    async def get(self) -> tuple[int, object, bytes]:
        while True:
            if self._control:
                return self._control.popleft()
            if self._live:
                return self._live.popleft()
            while self._bulk_order:
                phone_id = self._bulk_order.popleft()
                queue = self._bulk.get(phone_id)
                if not queue:
                    self._bulk.pop(phone_id, None)
                    continue
                item = queue.popleft()
                if queue:
                    self._bulk_order.append(phone_id)
                else:
                    self._bulk.pop(phone_id, None)
                return item
            self._ready.clear()
            await self._ready.wait()

    async def get_batch(self) -> tuple[list[tuple[int, object]], bytes]:
        """Pop the highest-priority frame, coalescing identical live frames across phones in strict per-phone FIFO order."""
        while True:
            if self._control:
                phone_id, client, frame = self._control.popleft()
                return [(phone_id, client)], frame
            if self._live:
                phone_id, client, frame = self._live.popleft()
                targets = [(phone_id, client)]
                if self._live:
                    seen_pids = {phone_id}
                    remaining: deque[tuple[int, object, bytes]] = deque()
                    while self._live:
                        pid, cli, other = self._live.popleft()
                        if pid not in seen_pids and (other is frame or (len(other) == len(frame) and other == frame)):
                            targets.append((pid, cli))
                            seen_pids.add(pid)
                        else:
                            remaining.append((pid, cli, other))
                            seen_pids.add(pid)
                    self._live = remaining
                return targets, frame
            while self._bulk_order:
                phone_id = self._bulk_order.popleft()
                queue = self._bulk.get(phone_id)
                if not queue:
                    self._bulk.pop(phone_id, None)
                    continue
                item = queue.popleft()
                if queue:
                    self._bulk_order.append(phone_id)
                else:
                    self._bulk.pop(phone_id, None)
                return [(item[0], item[1])], item[2]
            self._ready.clear()
            await self._ready.wait()

    def bulk_depth(self, phone_id: int) -> int:
        return len(self._bulk.get(phone_id, ()))

    def remove(self, client: object) -> None:
        self._control = deque(item for item in self._control if item[1] is not client)
        self._live = deque(item for item in self._live if item[1] is not client)
        for phone_id in list(self._bulk):
            remaining = deque(item for item in self._bulk[phone_id] if item[1] is not client)
            if remaining:
                self._bulk[phone_id] = remaining
            else:
                self._bulk.pop(phone_id, None)
        self._bulk_order = deque(pid for pid in self._bulk_order if pid in self._bulk)


def log_endpoint(value: str) -> str:
    """Describe a relay without URL credentials, query strings or private paths."""
    try:
        parts = urlsplit(value)
        host = parts.hostname or '?'
        if ':' in host: host = '['+host+']'
        return parts.scheme+'://'+host+(':'+str(parts.port) if parts.port else '')
    except ValueError:
        return '<invalid endpoint>'


def relay_binding_url(value: str) -> str:
    """Canonical trusted relay endpoint; never accept credential-bearing URLs."""
    parts = urlsplit(str(value).strip())
    scheme = {"https": "wss", "http": "ws"}.get(parts.scheme, parts.scheme)
    if (scheme not in {"ws", "wss"} or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment or parts.path not in {"", "/", "/ws", "/ws/"}):
        raise ValueError("Use an explicit relay https/wss URL without credentials")
    if scheme != "wss" and not loopback(parts.hostname):
        raise ValueError("Public relay account bindings require wss")
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = parts.port
    authority = host if port in {None, 443 if scheme == "wss" else 80} else f"{host}:{port}"
    return urlunsplit((scheme, authority, "/ws", "", ""))


class RelayBindings:
    """Explicit local owner mappings, independently revocable from relay grants."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries: dict[tuple[str, str, str], str] = {}
        self._stamp = None
        self.reload()

    def reload(self) -> None:
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if stamp == self._stamp:
                return
            data = json.loads(self.path.read_text(encoding="utf8"))
            entries = {}
            for entry in data.get("bindings", []):
                key = (relay_binding_url(entry["url"]), str(entry["code"]), str(entry["account"]))
                if all(key) and isinstance(entry.get("owner"), str) and entry["owner"]:
                    entries[key] = entry["owner"]
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            self.entries = {}
            self._stamp = None
            return
        self.entries = entries
        self._stamp = stamp

    def owner(self, url: str, code: str, account: str) -> str | None:
        self.reload()
        return self.entries.get((relay_binding_url(url), code, account))

    def bind(self, url: str, code: str, account: str, owner: str | None) -> None:
        self.reload()
        key = (relay_binding_url(url), code.strip(), account.strip())
        if not all(key) or len(account) > 128:
            raise ValueError("Room code and account ID are required")
        if owner:
            self.entries[key] = owner
        else:
            self.entries.pop(key, None)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + "." + secrets.token_hex(6) + ".tmp")
        try:
            temporary.write_text(json.dumps({"bindings": [
                {"url": url, "code": code, "account": account, "owner": owner}
                for (url, code, account), owner in sorted(self.entries.items())
            ]}, ensure_ascii=False, indent=2), encoding="utf8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self._stamp = None
        self.reload()


@dataclass
class RelayDelegation:
    client: object
    url: str
    code: str
    account: str
    expires: float
    owner: str
    generation: object


def load_token(explicit: str | None = None) -> str:
    path = STATE / "token"
    if explicit is not None:
        if not explicit or len(explicit) > 4096 or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in explicit):
            raise ValueError("Token must contain 1 to 4096 characters without whitespace or control characters")
        STATE.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE, prefix=".token-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(explicit)
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return explicit
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    STATE.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(18)
    path.write_text(token, encoding="utf-8")
    return token


def default_machine() -> str:
    name = (socket.gethostname() or "").strip()
    return name[:40] or "电脑"


def load_identity() -> dict:
    path = STATE / "machine.json"
    data = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, json.JSONDecodeError):
            data = {}
    project = str(data.get("project") or "默认")[:40] or "默认"
    return {"machine": default_machine(), "project": project}


def save_identity(machine: str, project: str) -> dict:
    ident = {
        "machine": default_machine(),
        "project": str(project or "默认")[:40] or "默认",
    }
    STATE.mkdir(parents=True, exist_ok=True)
    (STATE / "machine.json").write_text(json.dumps(ident, ensure_ascii=False, indent=2), encoding="utf-8")
    return ident


def _new_room_name(explicit: str | None = None) -> str:
    code = (explicit or "").strip() or default_machine()
    if len(code) > 128 or any(ord(char) < 32 or ord(char) == 127 for char in code):
        raise ValueError("Room name must contain 1 to 128 characters without control characters")
    return code


def load_code(explicit: str | None = None) -> str:
    path = STATE / "relay-code"
    if explicit is None and path.exists():
        saved = path.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    code = _new_room_name(explicit)
    STATE.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=STATE, prefix=".relay-code-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(code)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return code


class Daemon:
    def __init__(self, token: str) -> None:
        # Terminals and Worker Git commands inherit the daemon environment.
        self._coordinator_key = os.environ.pop('SUPERMONO_COORDINATOR_GEMINI_KEY', None)
        self.token = token
        self.started_at = time.monotonic()
        self.log_state_dir = Path(STATE).resolve()
        self.receive_dir = self.log_state_dir / 'received-files'
        self.file_receiver = None
        self._file_receiver_lock = asyncio.Lock()
        self._file_cleanup_tasks = set()
        self._sidecar_workers = {}
        self._sidecar_calls = set()
        self._sidecar_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='sma-files')
        self._input_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='sma-input')
        self._footer_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='sma-footer')
        self.accounts = Accounts(STATE / "accounts.json")
        self.hub = Hub()
        self.hub.decorate_catalog = self._add_cockpit_identity
        self.hub.task_events = TaskEventStore(STATE / "task-events.json")
        self.hub.default_owner = token
        self.journals = None
        self.managed = None
        self.worker_service = None
        self.coordinator = None
        self.cockpit_feed = None
        self._journal_started = False
        self.hub.journal_factory = self._start_journals
        self.hub.load_desktop()
        ident = load_identity()
        self.hub.set_identity(ident["machine"], ident["project"])
        self.relay_live: set[str] = set()
        self._relay_sockets: dict = {}
        self._direct_sockets: dict = {}
        self.direct_routes = None
        self.relay_targets: list[dict] = []
        self._uplinks: dict[str, tuple[asyncio.Task, str]] = {}
        self._relay_slot = 0
        self.relay_bindings = RelayBindings(STATE / "relay-bindings.json")
        self._relay_generations: dict[str, object] = {}
        self._delegations: dict[int, RelayDelegation] = {}

    def _start_journals(self):
        """Allocate recorder resources only when the terminal loop starts."""
        if not self._journal_started:
            self._journal_started = True
            try:
                from .conversation_manager import ConversationManager
                self.journals = ConversationManager(self.log_state_dir / 'journals',
                    default_token=self.token, accounts=self.accounts)
            except Exception:
                # Optional storage cannot prevent terminal startup. No private
                # paths, provider payloads or exception text enter diagnostics.
                LOGGER.warning('journal_unavailable reason=initialization_failed')
            self.hub.journals = self.journals
            if self.journals is not None:
                try:
                    from .managed_conversation import ManagedConversationService
                    pinned = Path.home() / '.codex/packages/app-server-daemon/releases/0.167.0-x86_64-pc-windows-msvc/bin/codex.exe'
                    from .managed_claude import load_deepseek_profile, load_glm_coding_profile
                    profiles = {}
                    for name, config, load in (
                            ('deepseek_profile', 'SUPERMONO_MANAGED_DEEPSEEK_ENV_FILE', load_deepseek_profile),
                            ('glm_coding_profile', 'SUPERMONO_MANAGED_GLM_CODING_ENV_FILE', load_glm_coding_profile)):
                        profile_path = os.environ.get(config)
                        if not profile_path:
                            continue
                        try:
                            profiles[name] = load(profile_path)
                        except Exception:
                            LOGGER.warning('managed_profile_unavailable name=%s', name)
                    manager = self.journals
                    managed = None
                    def credential_current(*args):
                        return (self.journals is manager and self.managed is managed
                            and self.hub.managed_service is managed
                            and self._managed_credential_authorized(*args))
                    managed = ManagedConversationService(self.hub, manager,
                        credential_authorized=credential_current,
                        binaries={'codex': str(pinned)} if pinned.is_file() else {}, **profiles)
                    self.managed = managed
                    self.hub.managed_service = self.journals.managed_sources = self.managed
                except Exception:
                    LOGGER.warning('managed_unavailable reason=initialization_failed')
                if self.managed is not None:
                    try:
                        from .bot_service import BotService
                        from .runtime_store import RuntimeStore
                        from .worker_service import WorkerService
                        runtime = RuntimeStore(self.log_state_dir / 'runtime')
                        runtime.recover_unverifiable()
                        self.worker_service = WorkerService(runtime,
                            BotService(self.log_state_dir, self.journals.store.host_installation_id),
                            self.log_state_dir, launch=self._launch_worker,
                            is_live=lambda worker: self._worker_target(worker) is not None,
                            set_controller=self._set_worker_controller,
                            max_workers=int(os.environ.get('SUPERMONO_WORKER_LIMIT', '3')),
                            journal_store=self.journals.store)
                        self._start_coordinator(runtime)
                    except Exception:
                        LOGGER.warning('worker_unavailable reason=initialization_failed')
            self._start_cockpit_feed()
        return self.journals

    def _start_cockpit_feed(self):
        settings = os.environ.get('SUPERMONO_COCKPIT_SOURCES_FILE')
        if not settings:
            return
        try:
            from .cockpit_feed import CockpitFeed
            from .coordinator_contract import digest
            previous_settings = os.environ.get('SUPERMONO_COCKPIT_PREVIOUS_SOURCES_FILE') or None
            feed = CockpitFeed(settings, self.log_state_dir / 'cockpit-feed', previous_settings=previous_settings)
            token = self.token
            feed.start(owner=digest(['cockpit-feed', token]), coordinator=self.coordinator,
                       authorized=lambda: self.cockpit_feed is feed and self.token == token)
            self.cockpit_feed = feed
        except Exception:
            LOGGER.warning('cockpit_feed_unavailable reason=initialization_failed')

    async def _cockpit_feed_request(self, client, action, params):
        from .assistant_provider import AnalysisError
        from .coordinator_contract import digest
        from .conversation_contract import JournalError
        from .cockpit_feed_store import CockpitFeedError
        from .runtime_store import RuntimeStoreError
        feed = getattr(self, 'cockpit_feed', None)
        token = client.token
        if (feed is None or not getattr(client, 'native_local', False) or client.delegated
                or client.token != self.token or not self.client_authorized(client)):
            raise JournalError('permission_denied')
        owner = digest(['cockpit-feed', client.token])

        def owner_current():
            return self.cockpit_feed is feed and token == self.token

        def authorized():
            return owner_current() and client.token == token and self.client_authorized(client)

        try:
            if action == 'cockpit_feed_list':
                result = await feed.snapshot(owner, self.coordinator)
            elif action == 'cockpit_feed_history':
                if 'before' not in params:
                    raise JournalError('invalid_input')
                result = await feed.history(owner, params['before'], params.get('epoch'), unread=params.get('unread', False))
            elif action == 'cockpit_feed_history_updates':
                result = await feed.history_updates(owner, params.get('ids'), params.get('epoch'))
            elif action == 'cockpit_feed_ask':
                result = await feed.ask(owner, params, self.coordinator, authorized=authorized,
                                        owner_current=owner_current, owner_token=token)
            elif action == 'cockpit_feed_ask_status':
                result = await feed.ask_status(owner, params.get('nonce'), self.coordinator, authorized=authorized)
            elif action in {'cockpit_feed_ask_history', 'cockpit_feed_ask_clear'}:
                result = await feed.ask_history(owner, self.coordinator, clear=action == 'cockpit_feed_ask_clear',
                                                authorized=authorized)
            elif action == 'cockpit_feed_enroll_source':
                result = await feed.enroll_source(owner, params, authorized=authorized)
            elif action == 'cockpit_feed_remove_source':
                result = await feed.remove_source(owner, params.get('source_id'), authorized=authorized)
            elif action == 'cockpit_feed_inspect':
                result = await feed.inspect_recordings(owner)
            elif action == 'cockpit_feed_read':
                result = await feed.read(owner, params.get('id'))
            elif action == 'cockpit_feed_set_automatic':
                result = await feed.set_automatic(owner, params, self.coordinator, authorized=authorized)
            else:
                result = await feed.suggest(owner, params, self.coordinator, authorized=authorized)
        except (AnalysisError, CockpitFeedError, RuntimeStoreError) as error:
            raise JournalError(error.code) from None
        if not authorized():
            raise JournalError('permission_denied')
        return result

    def _managed_profile_allowed(self, client):
        return (getattr(client, 'native_local', False) and not client.delegated
                and client.token == self.token and self.client_authorized(client))

    def _start_coordinator(self, runtime):
        key, self._coordinator_key = self._coordinator_key, None
        if os.environ.get('SUPERMONO_COORDINATOR') != '1':
            return
        try:
            from .coordinator_service import CoordinatorService
            from .coordinator_summary import ProjectSummary
            from .coordinator_config import configured_providers
            project = ProjectSummary(self.hub, self.managed.events, os.environ['SUPERMONO_COORDINATOR_PROJECT'])
            stop = self.log_state_dir / 'coordinator.disabled'
            disabled = threading.Event()
            def enabled():
                if stop.exists():
                    disabled.set()
                return not disabled.is_set()
            if enabled():
                provider, *alternatives = configured_providers(
                    os.environ.get('SUPERMONO_COORDINATOR_ENV_FILE'),
                    enabled=os.environ.get('SUPERMONO_COORDINATOR_PROVIDERS'), gemini_key=key,
                    gemini_model=os.environ.get('SUPERMONO_COORDINATOR_MODEL'),
                    allow_agy=bool(os.environ.get('SUPERMONO_COCKPIT_SOURCES_FILE')))
                room = os.environ.get('SUPERMONO_COORDINATOR_ROOM')
                group = (next((item for item in self.hub.groups.values()
                               if item.owner == self.token and item.channel == room), None)
                         if room else self.hub.ensure_owner(self.token))
                if group is None:
                    raise ValueError('unknown coordinator room')
                self.coordinator_project = project
                self.coordinator_group = group
                self.coordinator_room = group.channel
                self.coordinator = CoordinatorService(provider, runtime, enabled=enabled, alternatives=alternatives)
        except Exception:
            LOGGER.warning('coordinator_unavailable reason=initialization_failed')

    def _coordinator_allowed(self, client):
        service = getattr(self, 'coordinator', None)
        if service is None or not service.profiles or not service.enabled() or not getattr(client, 'coordinator', False):
            return False
        group = self.coordinator_group
        return (self.hub.groups.get(group.id) is group
                and group.owner == client.token == self.token and not client.delegated
                and group.channel == self.coordinator_room
                and (not client.channel or client.channel == self.coordinator_room))

    async def _coordinator_request(self, client, owner, action, params):
        from .assistant_provider import AnalysisError
        from .coordinator_contract import digest
        from .conversation_contract import JournalError
        from .runtime_store import RuntimeStoreError
        if not self._coordinator_allowed(client) or not self.client_authorized(client):
            raise JournalError('permission_denied')
        service, project = self.coordinator, self.coordinator_project
        token, channel = client.token, client.channel
        group = self.coordinator_group
        room = group.channel
        scope = digest([owner, group.id, room, project.identity])

        def current(session_id):
            if (self.coordinator is not service or self.token != token or not self.allowed(token)
                    or self.hub.groups.get(group.id) is not group or group.channel != room
                    or group.owner != token):
                raise AnalysisError('permission_denied')
            return project.evidence(group, session_id)

        try:
            if action == 'coordinator_scope':
                evidence = current(None)
                return {'provider': service.profile, 'providers': service.profiles, 'project': project.root.name,
                        'evidence_status': 'metadata', 'evidence': evidence,
                        'revision': int(digest([service.epoch, evidence])[:12], 16)}
            if action == 'coordinator_preview':
                result = service.preview(params, current)
            elif action == 'coordinator_submit':
                result = await service.submit(scope, params, current)
            elif action == 'coordinator_cancel':
                result = await service.cancel(scope, params.get('request_id'), current=current)
            else:
                last_ready = params.get('last_ready', False)
                if type(last_ready) is not bool or (
                        sum(key in params for key in ('last_ready', 'request_id', 'nonce')) > 1):
                    raise AnalysisError('invalid_input')
                if any(key in params and params[key] is None for key in ('request_id', 'nonce')):
                    raise AnalysisError('invalid_input')
                result = await service.status(scope, params.get('request_id'), current=current,
                                              last_ready=last_ready, nonce=params.get('nonce'))
            if (not self.client_authorized(client) or not self._coordinator_allowed(client)
                    or client.channel != channel or client.token != token):
                raise JournalError('permission_denied')
            return result
        except (AnalysisError, RuntimeStoreError) as exc:
            raise JournalError(exc.code) from None

    def _worker_target(self, worker):
        session = self.hub.sessions.get(worker.get('session_id'))
        if (session is None or session.interaction_mode != 'managed'
                or session.process_generation != worker.get('process_generation')
                or session.window_id != worker.get('window_id') or session.stop.is_set()):
            return None
        return dict(window_id=session.window_id, session_id=session.id,
                    journal_id=session.journal_id, process_generation=session.process_generation)

    def _set_worker_controller(self, worker, controller):
        from .conversation_contract import JournalError
        target = self._worker_target(worker)
        if target is None or self.managed is None:
            raise JournalError('worker_not_live')
        self.managed.set_worker_controller(target, controller)

    async def _launch_worker(self, owner, worker, bot, task):
        from .conversation_contract import JournalError
        token = self.token
        group = self.hub.ensure_owner(token)
        managed, service = self.managed, self.worker_service

        def authorized():
            return (managed is not None and self.managed is managed and self.worker_service is service
                    and self.allowed(token) and self.token == token
                    and self.hub.groups.get(group.id) is group and group.owner == token)

        async def report(status, **fields):
            await service.report(owner, worker['worker_id'], status, **fields)

        if not authorized():
            raise JournalError('worker_unavailable')
        return await managed.create_worker(owner, token, group.channel, group.id, worker, bot, task,
                                           authorize=authorized, on_status=report)

    def _worker_allowed(self, client):
        group = self.hub.groups.get('default')
        return (getattr(self, 'worker_service', None) is not None and self.managed is not None and
                getattr(client, 'bot_worker', False) and not client.delegated
                and client.token == self.token and
                (not client.channel or group is not None and client.channel == group.channel))

    def _managed_credential_authorized(self, owner_scope, owner_token, room, session):
        """Dispatch follows current credentials and target, not an open viewer."""
        try:
            if (not self.allowed(owner_token) or self.journals is None
                    or self.journals.owner_scope(owner_token, default_token=self.token,
                                               accounts=self.accounts) != owner_scope
                    or self.hub.sessions.get(session.id) is not session):
                return False
            window = self.hub.windows.get(session.window_id)
            group = self.hub.groups.get(window.group_id) if window is not None else None
            return group is not None and group.owner == owner_token and group.channel == room
        except (ValueError, AttributeError):
            return False

    def client_authorized(self, client) -> bool:
        if self.hub.clients.get(client.key) is not client or client.failure:
            return False
        if not client.delegated:
            return self.allowed(client.token)
        grant = self._delegations.get(id(client))
        if grant is None or grant.client is not client or grant.owner != client.token:
            return False
        return (self._relay_generations.get(grant.url) is grant.generation
                and grant.expires > time.time()
                and self.relay_bindings.owner(grant.url, grant.code, grant.account) == grant.owner)

    def delegated_client(self, url: str, code: str, generation: object, phone_id: int, ctrl: dict, key: str):
        account, expires = ctrl.get("account"), ctrl.get("expires")
        try:
            deadline = float(expires) if isinstance(expires, (int, float)) and not isinstance(expires, bool) else 0.0
        except OverflowError:
            return None
        if (not isinstance(account, str) or not account or len(account) > 128
                or not math.isfinite(deadline) or deadline <= time.time()
                or self._relay_generations.get(url) is not generation
                or any(name in ctrl for name in ("token", "session", "password"))):
            return None
        owner = self.relay_bindings.owner(url, code, account)
        if not owner:
            return None
        client = self.hub.attach(asyncio.Queue(QUEUE_FRAMES), key=key, token=owner)
        client.delegated = True
        self._delegations[id(client)] = RelayDelegation(client, url, code, account, deadline, owner, generation)
        client.authorize = lambda: self.client_authorized(client)
        client.reliable = ctrl.get("reliable") is True
        self.hub.ensure_owner(owner)
        return client

    def forget_relay_client(self, client, reason: str = "Relay authorization ended") -> None:
        if self.direct_routes is not None:
            self.direct_routes.disconnect(client)
        self._delegations.pop(id(client), None)
        # Failure and queue pruning precede detach broadcasts or socket shutdown.
        client.failure = reason
        while not client.queue.empty():
            client.queue.get_nowait()
        if self.hub.clients.get(client.key) is client:
            self.hub.detach(client.key)
        self._stop_sidecar_worker(client)
        if self.file_receiver is not None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                self.file_receiver.cancel_owner(client.key)
            else:
                cleanup = loop.create_task(self._sidecar_io(self.file_receiver.cancel_owner, client.key))
                self._file_cleanup_tasks.add(cleanup)
                def finished(task):
                    self._file_cleanup_tasks.discard(task)
                    if not task.cancelled() and task.exception() is not None:
                        LOGGER.warning('file_cleanup_failed error=%s', type(task.exception()).__name__)
                cleanup.add_done_callback(finished)

    async def _sidecar_io(self, function, *args):
        pending = asyncio.get_running_loop().run_in_executor(self._sidecar_executor, function, *args)
        self._sidecar_calls.add(pending)
        def finished(call):
            self._sidecar_calls.discard(call)
            if not call.cancelled():
                call.exception()  # Retrieve failures even if the viewer left.
        pending.add_done_callback(finished)
        # Cancelling a disconnected viewer cannot cancel a running disk call.
        # Retain it until completion so shutdown can close storage afterwards.
        return await asyncio.shield(pending)

    async def close_sidecars(self):
        """Called after sockets close; leave no optional-feature worker tasks."""
        if self.direct_routes is not None:
            routes, self.direct_routes = self.direct_routes, None
            await routes.aclose()
        jobs = [worker[1] for worker in self._sidecar_workers.values()]
        for job in jobs:
            job.cancel()
        if jobs:
            await asyncio.gather(*jobs, return_exceptions=True)
        if self._file_cleanup_tasks:
            await asyncio.gather(*list(self._file_cleanup_tasks), return_exceptions=True)
        if self._sidecar_calls:
            await asyncio.gather(*list(self._sidecar_calls), return_exceptions=True)
        if getattr(self, 'cockpit_feed', None) is not None:
            await self.cockpit_feed.aclose()
        if getattr(self, 'coordinator', None) is not None:
            await self.coordinator.aclose()
        if getattr(self, 'worker_service', None) is not None:
            await self.worker_service.aclose()
        if getattr(self, 'managed', None) is not None:
            await self.managed.aclose()
        if self.journals is not None:
            manager, self.journals = self.journals, None
            self.hub.journals = None
            # Queue behind outstanding disk calls; close only releases recorder
            # resources and suspends capture, it never seals a live PTY.
            if callable(getattr(manager, 'aclose', None)):
                await manager.aclose()
            else:
                await self._sidecar_io(manager.close)
        self._sidecar_executor.shutdown(wait=False, cancel_futures=True)
        self._input_executor.shutdown(wait=False, cancel_futures=True)
        self._footer_executor.shutdown(wait=False, cancel_futures=True)

    def _stop_sidecar_worker(self, client):
        worker = self._sidecar_workers.pop(id(client), None)
        if worker is not None:
            worker[1].cancel()

    def queue_sidecar_request(self, client, op, payload, close):
        """Keep disk-backed features off the terminal connection's receive lane."""
        identity = id(client)
        current = self._sidecar_workers.get(identity)
        if current is None:
            pending = asyncio.Queue(4)
            async def run():
                try:
                    while True:
                        operation, data = await pending.get()
                        try:
                            frames, code = await self._op(client, operation, data)
                        except ProtocolError:
                            continue
                        if code:
                            await close(code)
                            return
                        if self.hub.clients.get(client.key) is not client:
                            return
                        for frame in frames:
                            self.hub._send(client, frame)
                finally:
                    worker = self._sidecar_workers.get(identity)
                    if worker is not None and worker[1] is asyncio.current_task():
                        self._sidecar_workers.pop(identity, None)
            job = asyncio.create_task(run())
            current = (pending, job)
            self._sidecar_workers[identity] = current
        try:
            current[0].put_nowait((op, payload))
        except asyncio.QueueFull:
            if op == OP_JOURNAL:
                from .conversation_contract import JournalError, decode_json
                try:
                    request = decode_json(payload).get('request_id')
                    if isinstance(request, str) and 0 < len(request) <= 64:
                        self.hub._send(client, self._journal_frame(request, error='busy'))
                except JournalError:
                    pass
                return
            try:
                request = unpack_json(payload).get('request', '')
                if not isinstance(request, str) or len(request) > 64:
                    return
                self.hub._send(client, pack_json(op, {'request': request, 'ok': False,
                    'error_code': 'busy', 'error': '后台文件与助理任务繁忙，请稍后重试。'}))
            except ProtocolError:
                pass

    @staticmethod
    def _journal_frame(request_id, *, result=None, error=None):
        from .conversation_contract import MAX_ENVELOPE, canonical_json
        body = {'request_id': request_id, 'ok': error is None}
        body.update({'error': error} if error is not None else {'result': result})
        encoded = canonical_json(body)
        if len(encoded) > MAX_ENVELOPE:
            encoded = canonical_json({'request_id': request_id, 'ok': False, 'error': 'frame_too_large'})
        return pack(OP_JOURNAL, encoded)

    async def _journal_request(self, client, payload):
        from .conversation_contract import JournalError, canonical_json, checked_label, decode_json
        request_id = ''
        try:
            body = decode_json(payload)
            correlation = checked_label(body.get('request_id'), 64)
            canonical_json(correlation)
            request_id = correlation
            action, params = body.get('action'), body.get('params', {})
            fields = {'status': {'journal_id', 'session_id'}, 'list': {'cursor', 'limit'},
                      'read_page': {'journal_id', 'cursor', 'limit', 'projection', 'include_outcomes', 'bounded_scan'},
                      'read_content': {'journal_id', 'content_id', 'offset', 'limit'},
                      'list_sources': {'session_id', 'provider', 'project_root', 'provider_session_id'},
                      'bind_source': {'session_id', 'source_ref', 'terminal_generation'}}
            target_fields = {'window_id', 'session_id', 'process_generation', 'journal_id'}
            managed_fields = {
                'create_managed': {'session_id', 'process_generation', 'provider', 'nonce', 'profile'},
                'managed_provider_status': {'session_id', 'process_generation'},
                'managed_workspace_status': {'group'},
                'create_managed_workspace': {'group', 'workspace_scope', 'provider', 'nonce', 'profile'},
                'submit_managed': target_fields | {'nonce', 'text'},
                'managed_status': target_fields | {'nonce'},
                'submit_cockpit_feedback': target_fields | {'nonce', 'text', 'text_sha256', 'feedback', 'expires_at'},
                'cockpit_feedback_status': target_fields | {'nonce', 'feedback'},
                'interrupt_managed': target_fields | {'submission_id', 'provider_turn_id', 'nonce'},
                'respond_managed_permission': target_fields | {'submission_id', 'provider_turn_id',
                    'permission_request_id', 'decision', 'nonce'},
                'close_managed': target_fields | {'nonce'},
            }
            fields.update(managed_fields)
            bot_fields = {
                'bot_list': set(),
                'bot_create_bot': {'name', 'repo', 'provider', 'nonce'},
                'bot_propose': {'bot_id', 'title', 'task', 'nonce'},
                'bot_start': {'work_item_id', 'nonce', 'approved', 'context_revision'},
                'bot_take_control': {'worker_id', 'nonce'},
                'bot_relinquish': {'worker_id', 'nonce'},
                'bot_inspect': {'worker_id', 'work_item_id'},
                'bot_dialogue': {'work_item_id', 'cursor'},
            }
            fields.update(bot_fields)
            coordinator_fields = {
                'coordinator_scope': set(),
                'coordinator_preview': {'kind', 'session_id', 'question', 'provider'},
                'coordinator_submit': {'kind', 'session_id', 'question', 'revision', 'nonce', 'provider'},
                'coordinator_status': {'request_id', 'last_ready', 'nonce'},
                'coordinator_cancel': {'request_id'},
            }
            fields.update(coordinator_fields)
            feed_fields = {
                'cockpit_feed_list': set(),
                'cockpit_feed_history': {'before', 'epoch', 'unread'},
                'cockpit_feed_history_updates': {'ids', 'epoch'},
                'cockpit_feed_ask': {'question', 'provider', 'approve', 'revision', 'nonce', 'history_question', 'message_ids'},
                'cockpit_feed_ask_status': {'nonce'},
                'cockpit_feed_ask_history': set(),
                'cockpit_feed_ask_clear': set(),
                'cockpit_feed_enroll_source': {'endpoint', 'room', 'token', 'installation'},
                'cockpit_feed_remove_source': {'source_id'},
                'cockpit_feed_inspect': set(),
                'cockpit_feed_read': {'id'},
                'cockpit_feed_suggest': {'id', 'provider', 'approve', 'revision', 'attempt'},
                'cockpit_feed_set_automatic': {'enabled', 'provider', 'model', 'confirmed', 'sources'},
            }
            fields.update(feed_fields)
            if (set(body) - {'request_id', 'action', 'params'} or not isinstance(action, str)
                    or action not in fields or not isinstance(params, dict) or set(params) - fields[action]):
                raise JournalError()
            if not getattr(client, 'conversation_journal', False):
                raise JournalError('not_negotiated')
            if client.delegated:
                raise JournalError('permission_denied')
            if action == 'read_page' and 'include_outcomes' in params:
                if type(params['include_outcomes']) is not bool or params.get('projection') != 'conversation':
                    raise JournalError()
                if params['include_outcomes'] and client.token != self.token:
                    raise JournalError('permission_denied')
            if action in feed_fields:
                result = await self._cockpit_feed_request(client, action, params)
                return [self._journal_frame(request_id, result=result)], None
            manager = self.journals
            if manager is None:
                raise JournalError('unavailable')
            token, channel = client.token, client.channel
            owner = manager.owner_scope(token, default_token=self.token, accounts=self.accounts)
            rooms = {channel} if channel else None
            if action in coordinator_fields:
                result = await self._coordinator_request(client, owner, action, params)
                return [self._journal_frame(request_id, result=result)], None
            if action in bot_fields:
                if not self._worker_allowed(client) or not self.client_authorized(client):
                    raise JournalError('permission_denied')
                from .runtime_store import RuntimeStoreError
                from .bot_service import BotWorkerError
                try:
                    result = await self.worker_service.dispatch(owner, action.removeprefix('bot_'), params)
                except (RuntimeStoreError, BotWorkerError) as error:
                    raise JournalError(error.code) from None
                if not self.client_authorized(client):
                    return [], 4001
                if not self._worker_allowed(client) or client.token != token or client.channel != channel:
                    raise JournalError('permission_denied')
                return [self._journal_frame(request_id, result=result)], None
            if action in managed_fields:
                if not getattr(client, 'managed_conversation', False):
                    raise JournalError('not_negotiated')
                workspace_action = action in ('managed_workspace_status', 'create_managed_workspace')
                if workspace_action and not self._managed_profile_allowed(client):
                    raise JournalError('permission_denied')
                workspace_group_id = params.get('group') if workspace_action else None
                if workspace_action and not isinstance(workspace_group_id, str):
                    raise JournalError()
                workspace_group = self.hub.groups.get(workspace_group_id)
                workspace_channel = workspace_group.channel if workspace_group is not None else None
                managed = getattr(self, 'managed', None)
                if managed is None:
                    raise JournalError('unavailable')
                if action == 'managed_provider_status' and not callable(getattr(managed, 'provider_readiness', None)):
                    raise JournalError('unavailable')
                selected_profile = action == 'create_managed' and 'profile' in params
                local_profile_scope = (selected_profile or action == 'managed_provider_status') and self._managed_profile_allowed(client)
                if selected_profile and not local_profile_scope:
                    raise JournalError('permission_denied')
                assignment = None
                expiry = params.get('expires_at')
                if action in {'submit_cockpit_feedback', 'cockpit_feedback_status'}:
                    from .cockpit_feedback import assignment_current, authorize_at_hub, feedback_request
                    action, params, assignment = feedback_request(action, params)
                def managed_current():
                    return (self.client_authorized(client) and not client.delegated
                        and client.token == token and client.channel == channel
                        and self.journals is manager and self.managed is managed
                        and client.conversation_journal and client.managed_conversation
                        and (not (selected_profile or workspace_action) or self._managed_profile_allowed(client))
                        and (not workspace_action or self.hub.managed_service is managed
                            and workspace_group is not None and workspace_group.owner == token
                            and self.hub.groups.get(workspace_group_id) is workspace_group
                            and workspace_group.channel == workspace_channel)
                        and manager.owner_scope(token, default_token=self.token, accounts=self.accounts) == owner
                        and (assignment is None or assignment_current(
                            self.log_state_dir / 'cockpit-feedback.json', manager.store.host_installation_id,
                            owner, params, assignment, expiry)))
                if assignment is not None:
                    if not managed_current() or not await authorize_at_hub(
                            self.log_state_dir / 'cockpit-feedback.json', assignment, params,
                            action == 'managed_status') or not managed_current():
                        raise JournalError('permission_denied')
                result = await managed.handle(action, params, owner_scope=owner,
                    owner_token=token, rooms=rooms, authorize=managed_current,
                    event_cursor=client.managed_events and assignment is None,
                    **({'allow_profile': True} if local_profile_scope else {}),
                    **({'allow_workspace': True} if workspace_action else {}))
                if not self.client_authorized(client):
                    return [], 4001
                if not managed_current():
                    raise JournalError('permission_denied')
                if action == 'managed_provider_status' and not self._managed_profile_allowed(client):
                    result.pop('profiles', None)
                if assignment is not None:
                    receipt = result.get('receipt') if action == 'managed_status' else result
                    observation = 'accepted' if receipt and receipt.get('state') == 'accepted' else 'absent'
                    authorized = await authorize_at_hub(self.log_state_dir / 'cockpit-feedback.json',
                        assignment, params, action == 'managed_status', observation=observation)
                    if not authorized or not managed_current():
                        raise JournalError('permission_denied')
                    if action == 'managed_status':
                        result = {'receipt': receipt}
                return [self._journal_frame(request_id, result=result)], None
            source_action = action in {'list_sources', 'bind_source'}
            if source_action and token != self.token:
                raise JournalError('permission_denied')
            sid = params.get('session_id')
            target = self.hub.sessions.get(sid) if isinstance(sid, str) else None
            # Source selection always belongs to an exact live PTY generation.
            # Read-only archived targets are authorized by the store, independent
            # of whether the old Session remains in the live Hub catalog.
            if source_action and (target is None or not self.hub.owns(token, target.window_id)
                                  or not self.hub._channel_ok(client, target)):
                raise JournalError('not_found')
            generation = getattr(target, 'process_generation', None)
            pty = target.pty if target is not None else None
            if action == 'bind_source' and params.get('terminal_generation') != generation:
                raise JournalError('terminal_generation_mismatch')

            def current():
                if (not self.client_authorized(client) or client.delegated or client.token != token
                        or client.channel != channel or not getattr(client, 'conversation_journal', False)
                        or self.journals is not manager
                        or manager.owner_scope(client.token, default_token=self.token, accounts=self.accounts) != owner):
                    return False
                return (not source_action or self.hub.sessions.get(sid) is target
                        and target.pty is pty and getattr(target, 'process_generation', None) == generation
                        and self.hub.owns(token, target.window_id) and self.hub._channel_ok(client, target))

            if not current():
                raise JournalError('permission_denied')
            def execute():
                if not current():
                    raise JournalError('permission_denied')
                return manager.request(owner, action, params, rooms=rooms, allow_bind=token == self.token)
            result = await self._sidecar_io(execute)
            if not self.client_authorized(client):
                return [], 4001
            if not current():
                raise JournalError('permission_denied')
            return [self._journal_frame(request_id, result=result)], None
        except JournalError as error:
            if not self.client_authorized(client):
                return [], 4001
            return [self._journal_frame(request_id, error=error.code)], None
        except Exception:
            if not self.client_authorized(client):
                return [], 4001
            # No raw exception text or caller-controlled path enters the wire.
            return [self._journal_frame(request_id, error='unavailable')], None

    def _file_session_allowed(self, key, sid):
        current = self.hub.clients.get(key)
        session = self.hub.sessions.get(sid)
        return (current is not None and self.client_authorized(current)
                and not current.delegated and current.token == self.token
                and session is not None and self.hub._channel_ok(current, session))

    def set_relays(self, items) -> None:
        self.relay_targets = clean_relays(items)
        path = STATE / "relays.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.relay_targets, ensure_ascii=False, indent=2), encoding="utf-8")
        self.sync_relays()

    def sync_relays(self) -> None:
        wanted = {item["url"]: item["code"] for item in self.relay_targets}
        for url, (task, code) in list(self._uplinks.items()):
            if wanted.get(url) != code:
                task.cancel()
                self._uplinks.pop(url, None)
        for url, code in wanted.items():
            if url in self._uplinks:
                continue
            self._relay_slot += 1
            slot = str(self._relay_slot)
            self._uplinks[url] = (asyncio.create_task(relay_uplink(self, url, code, slot)), code)

    async def handle_socket(self, ws) -> None:
        first = None
        if '?' in ws.request.path:
            LOGGER.warning('client_rejected reason=query_authentication')
            await ws.close(code=4001, reason='Use first HELLO authentication')
            return
        authorization = ws.request.headers.get('Authorization', '')
        offered = authorization[7:] if authorization.startswith('Bearer ') else ''
        if not self.allowed(offered):
            try:
                first = await asyncio.wait_for(ws.recv(), FIRST_FRAME_S)
                if len(first) > 1024 * 1024:
                    raise ValueError("Oversized authentication frame")
                if isinstance(first, str):
                    if not self._local_peer(ws):
                        raise ValueError('Local account operation required')
                    body = json.loads(first)
                    if not isinstance(body, dict) or body.get('op') not in {'register', 'login', 'rotate'}:
                        raise ValueError('Invalid account operation')
                    reply = self.account_reply(body)
                    if reply.get('token'):
                        self.publish_tokens()
                    await ws.send(json.dumps(reply, ensure_ascii=False))
                    await ws.close()
                    return
                op, payload = unpack(first)
                if op != OP_HELLO:
                    raise ValueError('HELLO required')
                offered = str(unpack_json(payload).get('token') or '')
                if not offered and self._local_owner_peer(ws):
                    offered = self.token
                if not self.allowed(offered):
                    raise ValueError('Invalid credentials')
            except (asyncio.TimeoutError, ValueError, TypeError, ProtocolError):
                LOGGER.warning('client_rejected reason=authentication')
                await ws.close(code=4001)
                return
        queue: asyncio.Queue = asyncio.Queue(QUEUE_FRAMES)
        client = self.hub.attach(queue, token=offered)
        client.native_local = self._local_owner_peer(ws)
        LOGGER.info('client_connected clients=%d', len(self.hub.clients))
        sender = asyncio.create_task(self._send(ws, queue, client))
        self._direct_sockets[client.key] = (ws, sender)
        try:
            if first is not None:
                op, payload = unpack(first)
                frames, close_code = await self._op(client, op, payload)
                if close_code:
                    await ws.close(code=close_code)
                    return
                for frame in frames:
                    self.hub._send(client, frame)
            async for message in ws:
                if isinstance(message, str):
                    continue
                try:
                    op, payload = unpack(message)
                except ProtocolError:
                    continue
                if op in (OP_FILE_TRANSFER, OP_ASSISTANT_CONTEXT, OP_JOURNAL):
                    self.queue_sidecar_request(client, op, payload, lambda code: ws.close(code=code))
                    continue
                try:
                    frames, close_code = await self._op(client, op, payload)
                except ProtocolError:
                    continue
                if close_code:
                    await ws.close(code=close_code)
                    return
                for frame in frames:
                    self.hub._send(client, frame)
        finally:
            self._direct_sockets.pop(client.key, None)
            self.hub.detach(client.key)
            self._stop_sidecar_worker(client)
            if self.file_receiver is not None:
                await self._sidecar_io(self.file_receiver.cancel_owner, client.key)
            LOGGER.info('client_disconnected clients=%d', len(self.hub.clients))
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    async def _send(self, ws, queue: asyncio.Queue, client=None) -> None:
        try:
            while True:
                frame = await queue.get()
                if frame is None:
                    await ws.close(code=1013, reason=(client.failure if client else "Slow client")[:120])
                    return
                if not self._queued_frame_current(client, frame):
                    continue
                await ws.send(frame)
                supplement = await self.snapshot_supplement(client, frame)
                if supplement is not None:
                    await ws.send(supplement)
        except asyncio.CancelledError:
            return

    def _queued_frame_current(self, client, frame):
        if len(frame) < 5 or frame[4] != OP_RUNTIME_EVENT:
            return True
        events = getattr(getattr(self, 'managed', None), 'events', None)
        return (client is not None and events is not None and self.client_authorized(client)
                and events.delivery_current(client, frame[5:]))

    async def snapshot_supplement(self, client, frame):
        """Read a session's genuine footer after replay, without losing history."""
        if client is None or not isinstance(frame, bytes) or not self.client_authorized(client):
            return None
        try:
            opcode, payload = unpack(frame)
            context = None
            if opcode == OP_HISTORY_CONTEXT:
                from .hub import HISTORY_CHUNK_BYTES
                sid, context, raw_bytes = unpack_history_context(payload)
                if (context['kind'] not in ('snapshot', 'resume') or not client.history_context
                        or not client.multiplex or (context['v'] == 2 and not client.history_resume)):
                    return None
                tail = client.chunk_tails.get(sid)
                if tail is not None:
                    if len(raw_bytes) != 0 or (context.get('stream_id'), context['epoch'], context['end_position']) != tail:
                        return None
                    client.chunk_tails.pop(sid, None)
                elif client.history_chunks and len(raw_bytes) >= HISTORY_CHUNK_BYTES:
                    return None
                session = self.hub.sessions.get(sid)
            elif opcode != OP_SNAPSHOT:
                return None
            elif client.multiplex or client.key.startswith('relay-'):
                raw_sid, separator, _ = payload.partition(b'\0')
                if not separator:
                    return None
                sid = raw_sid.decode('utf-8')
                session = self.hub.sessions.get(sid)
            else:
                session = self.hub.view(client)
                sid = session.id if session is not None else ''
            if session is None:
                return None
            pty, dimensions = session.pty, (session.cols, session.rows)
            if context is not None and dimensions != (context['cols'], context['rows']):
                return None
            mode = (client.multiplex, client.key.startswith('relay-'))

            def current():
                return (self.client_authorized(client) and self.hub.sessions.get(sid) is session
                        and session.pty is pty and (session.cols, session.rows) == dimensions
                        and (context is None or session.pump.history_context()['epoch'] == context['epoch'])
                        and (context is None or context['v'] == 1 or session.pump.stream_id == context['stream_id'])
                        and (client.multiplex, client.key.startswith('relay-')) == mode
                        and self.hub._channel_ok(client, session)
                        and (sid in client.subscriptions if client.multiplex else
                             mode[1] or self.hub.view(client) is session))

            reader = getattr(pty, 'footer_patch', None)
            if not callable(reader) or not current():
                return None
            supplement = await asyncio.get_running_loop().run_in_executor(self._footer_executor, reader, *dimensions)
            if not current() or not isinstance(supplement, bytes) or not supplement or len(supplement) > 65536:
                return None
            return self.hub._feed_frame(client, OP_OUTPUT, sid, supplement)
        except Exception:
            # Recovery is optional. No terminal cells or credentials enter logs.
            return None

    async def _op(self, client, op: int, payload: bytes):
        if not self.client_authorized(client):
            self._revoke_clients()
            return [], 4001
        if op == OP_JOURNAL:
            return await self._journal_request(client, payload)
        if op == OP_DIRECT_SIGNAL:
            if self.direct_routes is not None:
                self.direct_routes.offer(client, payload)
            return [], None
        if op == OP_URL_OPEN:
            body = unpack_json(payload)
            request, url = body.get('request', ''), body.get('url', '')
            if not isinstance(request, str) or len(request) > 64:
                raise ProtocolError('Invalid URL open request')
            if not isinstance(url, str) or len(url) > 2048:
                raise ProtocolError('Invalid URL open target')
            parsed = urlsplit(url.strip())
            if parsed.scheme not in ('http', 'https') or not parsed.netloc:
                return [pack_json(OP_URL_OPEN, {'request': request, 'ok': False, 'error': '仅支持完整的 http(s) 链接。'})], None
            from .desktop_shell import open_in_browser
            opened = await asyncio.to_thread(open_in_browser, parsed.geturl(), browser_module=webbrowser)
            if not self.client_authorized(client):
                return [], 4001
            return [pack_json(OP_URL_OPEN, {'request': request, 'ok': bool(opened),
                                            **({} if opened else {'error': '电脑上的默认浏览器未能打开。'})})], None
        if op == OP_ASSISTANT_CONTEXT:
            body = unpack_json(payload)
            request, sid = body.get('request', ''), body.get('session', '')
            if not isinstance(request, str) or len(request) > 64 or not isinstance(sid, str) or len(sid) > 256:
                raise ProtocolError('Invalid assistant context request')
            session = self.hub.sessions.get(sid)
            def permitted():
                return (self.client_authorized(client) and not client.delegated and client.token == self.token
                        and session is not None and self.hub.sessions.get(sid) is session
                        and self.hub._channel_ok(client, session))
            if not permitted():
                return [pack_json(OP_ASSISTANT_CONTEXT, {'request': request, 'ok': False, 'error': '目标项目上下文不可用或未获授权。'})], None
            from .assistant_context import read_project_context
            context = await self._sidecar_io(read_project_context, session.cwd, os.environ.get('SUPERMONO_MYLIB', 'D:/aicoding/mylib'))
            if not self.client_authorized(client):
                return [], 4001
            if not permitted():
                return [pack_json(OP_ASSISTANT_CONTEXT, {'request': request, 'ok': False, 'error': '目标项目上下文已失效。'})], None
            return [pack_json(OP_ASSISTANT_CONTEXT, {'request': request, 'ok': True, **context})], None
        if op == OP_FILE_TRANSFER:
            body = unpack_json(payload)
            request = body.get('request', '')
            if not isinstance(request, str) or len(request) > 64:
                raise ProtocolError('Invalid file transfer request')
            if client.delegated or client.token != self.token:
                return [pack_json(OP_FILE_TRANSFER, {'request': request, 'ok': False, 'error_code': 'owner_required', 'error': '文件接收仅对后台所有者开放。'})], None
            async with self._file_receiver_lock:
                if self.file_receiver is None:
                    from .file_transfer_rpc import FileTransferRPC
                    try:
                        self.file_receiver = await self._sidecar_io(FileTransferRPC, self.receive_dir, self._file_session_allowed)
                    except (OSError, ValueError):
                        return [pack_json(OP_FILE_TRANSFER, {'request': request, 'ok': False, 'error_code': 'unavailable', 'error': '文件接收目录暂不可用。'})], None
            # Bounded chunks use their own protocol; never enter a PTY queue.
            result = await self._sidecar_io(self.file_receiver.handle, client.key, body)
            if not self.client_authorized(client):
                return [], 4001
            if result.get('ok') and not self._file_session_allowed(client.key, body['session']):
                await self._sidecar_io(self.file_receiver.handle, client.key,
                    {'request': request, 'action': 'cancel', 'session': body['session'], 'id': result.get('id')})
                result = {'request': request, 'ok': False, 'error_code': 'session_unavailable', 'error': '目标窗口已关闭或不再授权。'}
            return [pack_json(OP_FILE_TRANSFER, result)], None
        if op == OP_DAEMON_LOGS:
            body = unpack_json(payload)
            request = body.get('request', '')
            lines = body.get('lines', 80)
            if not isinstance(request, str) or len(request) > 64 or type(lines) is not int or lines < 0:
                raise ProtocolError('Invalid daemon log request')
            from . import __version__
            reply = {'request': request, 'pid': os.getpid(), 'uptime_seconds': int(time.monotonic()-self.started_at), 'version': __version__}
            if client.delegated or client.token != self.token:
                return [pack_json(OP_DAEMON_LOGS, {**reply, 'error_code': 'owner_required', 'error': '运行日志仅对后台所有者开放。'})], None
            from .daemon_logs import read_log_tail
            try:
                text = await asyncio.to_thread(read_log_tail, self.log_state_dir, min(lines, 200))
            except OSError:
                text = None
            # Reading a file may outlive an authorization or socket generation.
            if not self.client_authorized(client) or client.delegated or client.token != self.token:
                return [], 4001
            result = {'text': text} if text is not None else {'error_code': 'unavailable', 'error': '运行日志暂不可用，请检查日志目录权限。'}
            return [pack_json(OP_DAEMON_LOGS, {**reply, **result})], None
        if op == OP_HELLO:
            body = unpack_json(payload) if payload else {}
            offered = str(body.get("token") or "")
            if client.delegated and any(name in body for name in ("token", "session", "password", "account")):
                return [], 4001
            if offered and offered != client.token:
                if not client.token and self.allowed(offered):
                    client.token = offered
                else:
                    return [], 4001
            if not self.client_authorized(client):
                return [], 4001
            client.conversation_journal = (type(body.get('conversation_journal')) is int
                                           and body['conversation_journal'] == 1 and not client.delegated)
            client.managed_conversation = (client.conversation_journal
                and type(body.get('managed_conversation')) is int and body['managed_conversation'] == 1)
            client.bot_worker = (client.managed_conversation
                and type(body.get('bots')) is int and body['bots'] == 1
                and type(body.get('workers')) is int and body['workers'] == 1)
            client.coordinator = (client.managed_conversation
                and type(body.get('coordinator')) is int and body['coordinator'] == 1)
            client.direct_webrtc = (body.get('multiplex') is True and type(body.get('direct_webrtc')) is int
                                    and body['direct_webrtc'] == 1 and self.direct_routes is not None
                                    and self.direct_routes.binding(client) is not None)
            client.multiplex = body.get("multiplex") is True
            client.managed_events = (client.managed_conversation and client.multiplex
                and getattr(getattr(self, 'managed', None), 'events', None) is not None
                and type(body.get('managed_events')) is int and body['managed_events'] == 1)
            if not client.managed_events:
                client.managed_after.clear()
            client.reliable = body.get("reliable") is True
            client.history_context = client.multiplex and type(body.get('history_context')) is int and body['history_context'] == 1
            client.history_resume = client.history_context and type(body.get('history_resume')) is int and body['history_resume'] == 1
            client.history_chunks = client.history_resume and type(body.get('history_chunks')) is int and body['history_chunks'] == 1
            self.hub.ensure_owner(client.token)
            if body.get("channel") is not None:
                self.hub.subscribe(client, str(body.get("channel") or ""))
            chosen = body.get("window")
            if chosen in self.hub.windows and self.hub.owns(client.token, str(chosen)):
                self.hub.select(client, chosen)
            return [self._state(client)], None
        if op == OP_TASK_SUBSCRIBE:
            body = unpack_json(payload) if payload else {}
            after = body.get("after", "")
            if not isinstance(after, str) or len(after) > 128:
                raise ProtocolError("Invalid task event cursor")
            return self.hub.subscribe_task_events(client, after, body.get("replay") is not False), None
        if op == OP_SUBSCRIBE:
            body = unpack_json(payload)
            sessions = body.get("sessions")
            if isinstance(sessions, list) and len(sessions) <= 256:
                history_after = None
                if 'history_after' in body and client.history_resume:
                    history_after = body['history_after']
                    if (not isinstance(history_after, dict) or len(history_after) > 256
                            or any(not isinstance(sid, str) or not sid
                                   or any(ord(char) < 32 or ord(char) == 127 or 0xd800 <= ord(char) <= 0xdfff for char in sid)
                                   or len(sid.encode('utf-8')) > 256
                                   or not isinstance(cursor, dict) or set(cursor) != {'position', 'epoch', 'stream_id'}
                                   or not valid_stream_id(cursor['stream_id'])
                                   or any(type(cursor[key]) is not int or not 0 <= cursor[key] <= 9007199254740991
                                          for key in ('position', 'epoch'))
                                   for sid, cursor in history_after.items())):
                        raise ProtocolError('Invalid history cursor')
                refresh_sessions = body.get("refresh_sessions")
                if refresh_sessions is not None and (
                        not isinstance(refresh_sessions, list) or len(refresh_sessions) > 256
                        or any(not isinstance(sid, str) for sid in refresh_sessions)):
                    raise ProtocolError('Invalid refresh sessions')
                prior = set(client.subscriptions)
                if body.get("refresh") is True:
                    existing = [sid for sid in dict.fromkeys(sessions) if isinstance(sid, str) and sid in prior]
                elif refresh_sessions is not None:
                    existing = [sid for sid in dict.fromkeys(refresh_sessions) if sid in prior]
                else:
                    existing = None
                if body.get('replay') is False and existing is None:
                    self.hub.set_subscriptions(client, sessions, replay=False)
                else:
                    self.hub.set_subscriptions(client, sessions, history_after=history_after)
                if existing:
                    # Newly added sessions already received their initial snapshot above.
                    self.hub.refresh_subscriptions(client, existing)
                events = getattr(getattr(self, 'managed', None), 'events', None)
                if client.managed_events and events is not None:
                    events.subscribe(client, body.get('managed_after'))
            return [self._state(client)], None
        if op == OP_INPUT_SESSION:
            sid, separator, data = payload.partition(b"\0")
            if separator and len(sid) == 8:
                try:
                    session_id = sid.decode("ascii")
                except UnicodeDecodeError:
                    return [], None
                await asyncio.get_running_loop().run_in_executor(
                    self._input_executor, self.hub.write_session, client, session_id, data
                )
            return [], None
        if op == OP_WINDOW:
            body = unpack_json(payload) if payload else {}
            window = self.hub.open_window(body.get("title"), str(body.get("group") or ""), client.token)
            LOGGER.info('window_opened windows=%d', len(self.hub.windows))
            self.hub.select(client, window.id)
            return [self._state(client)], None
        if op == OP_SELECT:
            body = unpack_json(payload)
            self.hub.select(client, str(body.get("window") or ""))
            return [self._state(client)], None
        if op == OP_OPEN:
            body = unpack_json(payload)
            window_id = str(body.get("window") or "")
            if self.hub.owns(client.token, window_id) and self._window_has_managed(window_id):
                return [self._state(client, error='请在原始 CLI 窗口中新建终端。')], None
            if not self.hub.owns(client.token, window_id):
                window_id = self.hub.open_window(group_id=str(body.get("group") or ""), owner=client.token).id
                self.hub.select(client, window_id)
            try:
                session = self.hub.open_cli(window_id, str(body.get("shell") or "powershell"), body.get("cwd"))
            except FileNotFoundError as exc:
                LOGGER.warning('terminal_open_failed error=%s', type(exc).__name__)
                return [self._state(client, error=str(exc))], None
            self.hub.follow(client, session.id)
            LOGGER.info('terminal_opened windows=%d terminals=%d', len(self.hub.windows), len(self.hub.sessions))
            return [self._state(client)], None
        if op == OP_FOCUS:
            body = unpack_json(payload)
            self.hub.focus(client, str(body.get("session") or ""))
            return [self._state(client)], None
        if op == OP_INPUT:
            if not client.multiplex:
                await asyncio.get_running_loop().run_in_executor(
                    self._input_executor, self.hub.write, client, payload
                )
            return [], None
        if op == OP_RESIZE:
            body = unpack_json(payload)
            try:
                cols = int(body.get("cols", 100))
                rows = int(body.get("rows", 28))
            except (TypeError, ValueError):
                return [], None
            if client.multiplex:
                accepted = await asyncio.to_thread(
                    self.hub.resize_session, client, str(body.get("session") or ""), cols, rows,
                    body.get("take_control") is True,
                )
                ack = {"session": str(body.get("session") or ""), "request": body.get("request"), "accepted": accepted}
                return [self._state(client, resize_ack=ack)], None
            await asyncio.to_thread(self.hub.resize, client, cols, rows)
            return [], None
        if op == OP_CLOSE:
            from .pty import PtyCloseError
            body = unpack_json(payload) if payload else {}
            wid = str(body.get('window') or '')
            requested = self.hub.sessions.get(str(body.get('session') or ''))
            req = body.get('request')
            ack = None
            if req is not None:
                if wid or not isinstance(req, str) or not 1 <= len(req) <= 64:
                    raise ProtocolError('Invalid session close request')
                fields = ('session', 'window_id', 'process_generation')
                if any(not isinstance(body.get(key), str) or not 1 <= len(body[key]) <= 128 for key in fields):
                    raise ProtocolError('Invalid session close target')
                ack = {key: body[key] for key in fields}
                ack.update(request=req, closed=False)
                if requested is None or not self.hub.owns(client.token, requested.window_id) or not self.hub._channel_ok(client,requested):
                    return [self._state(client,close_ack=dict(ack,error='target_unavailable'))],None
                if requested.window_id != ack['window_id'] or requested.process_generation != ack['process_generation']:
                    return [self._state(client,close_ack=dict(ack,error='target_changed'))],None
            if (wid and self.hub.owns(client.token, wid) and self._window_has_managed(wid)
                    or not wid and requested is not None and requested.interaction_mode == 'managed'
                    and self.hub.owns(client.token, requested.window_id)):
                return [self._state(client, error='请使用对话记录模式的关闭会话按钮。',
                    close_ack=dict(ack,error='managed_requires_own_close') if ack else None)], None
            before = len(self.hub.windows), len(self.hub.sessions)
            try:
                if wid:
                    if self.hub.owns(client.token, wid):
                        window = self.hub.windows[wid]
                        for session in list(window.sessions.values()):
                            if not self.client_authorized(client):
                                return [], 4001
                            if self.hub.sessions.get(session.id) is session and self.hub.owns(client.token, wid):
                                await self.hub.end_native_session(session)
                        if self.hub.windows.get(wid) is window and not window.sessions and self.hub.owns(client.token, wid):
                            self.hub.close_window(wid)
                elif requested is not None and self.hub.owns(client.token, requested.window_id):
                    await self.hub.end_native_session(requested)
            except PtyCloseError:
                return [self._state(client,error='无法确认后台进程已退出，请检查并重试。',
                    close_ack=dict(ack,error='process_still_alive') if ack else None)],None
            if not self.client_authorized(client):
                return [],4001
            if before != (len(self.hub.windows), len(self.hub.sessions)):
                LOGGER.info('terminal_closed windows=%d terminals=%d', len(self.hub.windows), len(self.hub.sessions))
            return ([self._state(client,close_ack=dict(ack,closed=True))] if ack else []),None
        if op == OP_PING:
            return [pack(OP_PONG, payload)], None
        if op == OP_GROUP:
            body = unpack_json(payload) if payload else {}
            action = str(body.get("action") or "")
            if action == 'move':
                wid = str(body.get('window') or '')
                if self.hub.owns(client.token, wid) and self._window_has_managed(wid):
                    return [self._state(client, error='请先结束记录会话，再调整分组。')], None
            elif action in {'delete', 'rename'}:
                group = self.hub.groups.get(str(body.get('id') or ''))
                changes_room = (action == 'delete' or isinstance(body.get('channel'), str)
                                and body['channel'].strip() and body['channel'].strip() != getattr(group, 'channel', None))
                if (group is not None and group.owner == client.token and changes_room
                        and any(window.group_id == group.id and self._window_has_managed(window.id)
                                for window in self.hub.windows.values())):
                    return [self._state(client, error='请先结束记录会话，再调整分组。')], None
            if action == "create":
                self.hub.add_group(str(body.get("name") or ""), str(body.get("channel") or ""), client.token)
            elif action == "rename":
                self.hub.rename_group(str(body.get("id") or ""), body.get("name"), body.get("channel"), client.token)
            elif action == "delete":
                self.hub.delete_group(str(body.get("id") or ""), client.token)
            elif action == "move":
                self.hub.move_window(str(body.get("window") or ""), str(body.get("group") or ""), client.token)
            elif action == "subscribe":
                self.hub.subscribe(client, str(body.get("channel") or ""))
            elif action == "presets":
                if client.token == self.token and not client.delegated:
                    self.hub.save_presets(body.get("presets"))
            elif action == "title":
                if self.hub.owns(client.token, str(body.get("window") or "")):
                    self.hub.rename_window(str(body.get("window") or ""), str(body.get("title") or ""))
            elif action == "autotitle":
                if self.hub.owns(client.token, str(body.get("window") or "")):
                    self.hub.autotitle(str(body.get("window") or ""))
            elif action == "tab-theme":
                if self.hub.owns(client.token, str(body.get("window") or "")):
                    self.hub.set_tab_theme(str(body.get("window") or ""), str(body.get("theme") or ""))
            elif action == "relays":
                if client.token == self.token and not client.delegated:
                    self.set_relays(body.get("relays"))
            elif action == "identity":
                if client.token == self.token and not client.delegated:
                    ident = save_identity(default_machine(), str(body.get("project") or ""))
                    self.hub.set_identity(ident["machine"], ident["project"])
                    await self.push_identity()
            return [self._state(client)], None
        return [], None

    def _window_has_managed(self, window_id):
        window = self.hub.windows.get(window_id)
        return window is not None and any(session.interaction_mode == 'managed'
                                         for session in window.sessions.values())

    def allowed(self, token: str) -> bool:
        if token and token == self.token:
            return True
        return bool(token) and token in self.accounts.tokens()

    def account_reply(self, body: dict) -> dict:
        email = str(body.get("email") or body.get("name") or "")
        op = str(body.get("op") or "")
        try:
            if op == "register":
                token = self.accounts.register(email, str(body.get("password") or ""))
            elif op == "login":
                token = self.accounts.login(email, str(body.get("password") or ""))
            elif op == "rotate":
                token = self.accounts.rotate(email, str(body.get("password") or ""))
            else:
                raise ValueError("需要登录或注册")
        except ValueError as exc:
            return {"op": "auth", "id": body.get("id"), "error": str(exc)}
        self._revoke_clients()
        self.hub.ensure_owner(token)
        return {"op": "auth", "id": body.get("id"), "token": token, "email": email}

    def access_tokens(self) -> list[str]:
        found = []
        if self.token:
            found.append(self.token)
        for token in self.accounts.tokens():
            if token not in found:
                found.append(token)
        return found

    def _local_peer(self, ws) -> bool:
        try:
            host = ws.remote_address[0]
        except Exception:
            return False
        return host in {"127.0.0.1", "::1"}

    def _local_owner_peer(self, ws) -> bool:
        """Only an IPv4 loopback request may omit the direct owner credential."""
        try:
            return (ws.remote_address[0] == "127.0.0.1"
                    and urlsplit("http://" + ws.request.headers.get("Host", "")).hostname == "127.0.0.1"
                    and request_allowed(ws, ws.request))
        except (AttributeError, IndexError, TypeError, ValueError):
            return False

    async def _auth_only(self, ws) -> None:
        if not self._local_peer(ws):
            await ws.close(code=4001)
            return
        try:
            raw = await asyncio.wait_for(ws.recv(), 8)
            body = json.loads(raw) if isinstance(raw, str) else {}
        except (asyncio.TimeoutError, json.JSONDecodeError, TypeError):
            await ws.close(code=4001)
            return
        reply = self.account_reply(body)
        if reply.get("token"):
            self.publish_tokens()
        await ws.send(json.dumps(reply, ensure_ascii=False))
        await ws.close()

    def _revoke_clients(self) -> None:
        closing = []
        for client in list(self.hub.clients.values()):
            if self.client_authorized(client):
                continue
            # Mark failed before detach broadcasts, and prune all queued terminal bytes.
            self.hub.fail_client(client, 'Credentials revoked')
            socket = self._direct_sockets.pop(client.key, None)
            if socket is not None:
                ws, sender = socket
                sender.cancel()
                closing.append(ws)
        # Routing and pending sends for every revoked client are removed before shutdown.
        for ws in closing:
            asyncio.get_running_loop().create_task(ws.close(code=4001, reason='Credentials revoked'))

    def publish_tokens(self) -> None:
        self._revoke_clients()
        payload = json.dumps({"op": "tokens", "tokens": self.access_tokens()})
        for sock in list(getattr(self, "_relay_sockets", {}).values()):
            try:
                asyncio.get_running_loop().create_task(sock.send(payload))
            except RuntimeError:
                pass

    def service_status(self) -> dict:
        relays = []
        for item in self.relay_targets:
            relays.append({"name": item.get("name") or item["url"], "url": item["url"], "up": item["url"] in self.relay_live})
        from . import __version__
        return {
            "ok": True,
            "pid": os.getpid(),
            "version": __version__,
            "uptime_seconds": int(time.monotonic()-self.started_at),
            "accounts": len(self.accounts.users),
            "windows": len(self.hub.windows),
            "sessions": len(self.hub.sessions),
            "relays": relays,
        }

    async def push_identity(self) -> None:
        payload = json.dumps({
            "op": "identity",
            "machine": self.hub.machine,
            "project": self.hub.project,
        }, ensure_ascii=False)
        for ws in list(self._relay_sockets.values()):
            try:
                await ws.send(payload)
            except Exception:
                pass

    def publish_status(self) -> None:
        for client in list(self.hub.clients.values()):
            if client.key.startswith("relay-"):
                continue
            self.hub._send(client, self._state(client))

    def _state(self, client, error: str | None = None, resize_ack: dict | None = None, close_ack: dict | None = None) -> bytes:
        visible = self.hub.summary(client.token, history_context=True) if client.history_context else self.hub.summary(client.token)
        if not getattr(client, 'conversation_journal', False) or client.delegated or self.journals is None:
            visible = {**visible, 'capabilities': {key: value for key, value in visible['capabilities'].items()
                                                  if key != 'conversation_journal'}}
        if not client.managed_conversation or client.delegated or getattr(self, 'managed', None) is None:
            visible['capabilities'] = {key: value for key, value in visible['capabilities'].items()
                                       if key != 'managed_conversation'}
        service = self.service_status()
        service['owner_authenticated'] = client.token == self.token and not client.delegated
        if client.token == self.token and not client.delegated:
            service['relays'] = [{**status, 'code': target['code']}
                                 for status, target in zip(service['relays'], self.relay_targets)]
        service["windows"] = len(visible["windows"])
        service["sessions"] = sum(len(item["sessions"]) for item in visible["windows"])
        body = {**visible, "selected": client.window_id or "", "session": client.session_id or "", "service": service,
                "controls": self.hub.controls(client) if client.multiplex else {}}
        self._add_cockpit_identity(client, body)
        if error:
            body["error"] = error
        if resize_ack is not None:
            body["resize_ack"] = resize_ack
        if close_ack is not None:
            body["close_ack"] = close_ack
        return pack_json(OP_HELLO_OK, body)

    def _add_cockpit_identity(self, client, body):
        # OP2 and OP7 both carry complete, freshly negotiated capabilities.
        installation = getattr(getattr(self.journals, 'store', None), 'host_installation_id', None)
        if (client.conversation_journal and not client.delegated and client.token == self.token
                and self.journals is not None and self.client_authorized(client)):
            body['capabilities'] = {**body['capabilities'], 'cockpit_turn_outcomes': 1, 'cockpit_bounded_scan': 1}
        if client.direct_webrtc and self.direct_routes is not None:
            direct = self.direct_routes.binding(client)
            if direct is not None:
                body['direct_runtime_epoch'] = direct.runtime_epoch
                body['direct_ice_servers'] = list(self.direct_routes.ice_servers)
                body['capabilities'] = {**body['capabilities'], 'direct_webrtc': 1}
        if installation and self._worker_allowed(client):
            body['host_installation_id'] = installation
            body['capabilities'] = {**body['capabilities'], 'bots': 1, 'workers': 1}
        if installation and self._coordinator_allowed(client):
            body['host_installation_id'] = installation
            body['capabilities'] = {**body['capabilities'], 'coordinator': 1}
        if (client.conversation_journal and client.managed_conversation and not client.delegated
                and body['capabilities'].get('managed_conversation')
                and callable(getattr(self.managed, 'provider_readiness', None))):
            body['capabilities'] = {**body['capabilities'], 'managed_provider_readiness': 1}
            if self._managed_profile_allowed(client) and callable(getattr(self.managed, 'workspace_readiness', None)):
                body['capabilities']['managed_workspace_create'] = 1
        if (installation and client.managed_events and self.managed is not None
                and not client.delegated and body['capabilities'].get('managed_conversation')):
            body['host_installation_id'] = installation
            body['capabilities'] = {**body['capabilities'], 'managed_events': 1}
        if (installation and not client.delegated and client.conversation_journal
                and (self.log_state_dir / 'cockpit-feedback.json').is_file()):
            body['host_installation_id'] = installation
            if client.managed_conversation and self.managed is not None and body['capabilities'].get('managed_conversation'):
                body['capabilities'] = {**body['capabilities'], 'cockpit_feedback': 1}

    async def serve_http(self, connection, request):
        page = importlib.reload(web)
        if not request_allowed(connection, request, getattr(self, 'allowed_origins', ())):
            return page.text_response(connection, 403, 'Forbidden', 'text/plain')
        path = request.path.split("?", 1)[0]
        content = page.page_content(path)
        if content is not None:
            text, content_type = content
            return page.text_response(connection, 200, text, content_type)
        if path == "/health":
            payload = {'ok': True, 'role': 'daemon'}
            return page.text_response(connection, 200, json.dumps(payload), "application/json")
        if path != "/ws":
            return page.text_response(connection, 404, "not found", "text/plain; charset=utf-8")
        return None


def load_relays() -> list[dict]:
    path = STATE / "relays.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def clean_relays(items) -> list[dict]:
    cleaned = []
    seen = set()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        code = str(item.get("code") or "").strip()
        if url.startswith("http://"):
            url = "ws://" + url[7:]
        elif url.startswith("https://"):
            url = "wss://" + url[8:]
        elif url and not url.startswith(("ws://", "wss://")):
            url = "ws://" + url
        url = migrate_legacy_relay(url)
        url = url.rstrip("/")
        parts = urlsplit(url)
        if parts.scheme in {"ws", "wss"} and parts.path in {"", "/"}:
            url = urlunsplit((parts.scheme, parts.netloc, "/ws", parts.query, ""))
        if not url or not code or url in seen:
            continue
        seen.add(url)
        name = str(item.get("name") or url).strip()[:40] or url
        cleaned.append({"name": name, "url": url, "code": code, **({'owner_secret': str(item['owner_secret'])} if item.get('owner_secret') else {})})
    return cleaned


async def relay_uplink(daemon: Daemon, url: str, code: str, slot: str) -> None:
    import websockets

    target = urlsplit(url)
    if target.scheme != 'wss' and not loopback(target.hostname or ''):
        LOGGER.warning('relay_refused reason=insecure_transport')
        return
    while True:
        try:
            async with websockets.connect(url, max_size=1024 * 1024) as ws:
                try:
                    await ws.send(json.dumps({
                        "op": "host",
                        "code": code,
                        "tokens": daemon.access_tokens(),
                        "owner_secret": next((item.get("owner_secret", "") for item in daemon.relay_targets if item["url"] == url and item["code"] == code), ""),
                        "machine": daemon.hub.machine,
                        "project": daemon.hub.project,
                        "flow_control": 1,
                        "stream_fanout": 1,
                        "control_channel": 1,
                    }))
                    ack = json.loads(await ws.recv())
                    if ack.get("op") != "ready":
                        raise RuntimeError(ack)
                    flow_control = ack.get("flow_control") == 1
                    stream_fanout = ack.get("stream_fanout") == 1
                    ctrl_token = str(ack.get("ctrl_token") or "") if ack.get("control_channel") == 1 else ""
                    ctrl_ws_box: list[object | None] = [None]
                    generation = object()
                    daemon._relay_generations[url] = generation
                    daemon._relay_sockets[url] = ws
                    daemon.relay_live.add(url)
                    LOGGER.info('relay_connected server=%s room=%s fanout=%d ctrl=%d',
                                log_endpoint(url), code, int(stream_fanout), int(bool(ctrl_token)))
                    daemon.publish_status()
                    uplink = RelayUplinkScheduler()
                    phones: dict[int, tuple[object, asyncio.Task]] = {}

                    def route_valid(phone_id, client) -> bool:
                        current = phones.get(phone_id)
                        return (current is not None and current[0] is client
                                and daemon._relay_generations.get(url) is generation
                                and daemon.client_authorized(client))

                    def remove_route(phone_id: int, reason: str = "Relay client left"):
                        current = phones.pop(phone_id, None)
                        if current is None:
                            return
                        client, job = current
                        client.backpressure = None
                        daemon.forget_relay_client(client, reason)
                        LOGGER.info('relay_client_disconnected clients=%d', len(daemon.hub.clients))
                        if job is not asyncio.current_task():
                            job.cancel()
                        uplink.remove(client)

                    async def disconnect(phone_id: int, reason: str, close_code: int = 4001) -> None:
                        remove_route(phone_id, reason)
                        await ws.send(json.dumps({"op": "disconnect", "id": phone_id,
                                                  "code": close_code, "reason": reason}))

                    async def handle_phone_binary(phone_id: int, raw_frame: bytes) -> None:
                        route = phones.get(phone_id)
                        if route is None:
                            return
                        client = route[0]
                        if not route_valid(phone_id, client):
                            await disconnect(phone_id, "Relay authorization ended")
                            return
                        try:
                            op, payload = unpack(raw_frame)
                        except ProtocolError:
                            return
                        if op in (OP_FILE_TRANSFER, OP_ASSISTANT_CONTEXT, OP_JOURNAL):
                            async def close_sidecar(close_code, phone_id=phone_id, attached=client):
                                if phones.get(phone_id, (None,))[0] is attached:
                                    await disconnect(phone_id, 'Invalid credentials', close_code)
                            daemon.queue_sidecar_request(client, op, payload, close_sidecar)
                            return
                        frames, _close = await daemon._op(client, op, payload)
                        if _close:
                            await disconnect(phone_id, "Invalid credentials", _close)
                            continue_noop = None
                            return
                        for frame in frames:
                            daemon.hub._send(client, frame)

                    async def control_lane() -> None:
                        if not ctrl_token:
                            return
                        while daemon._relay_generations.get(url) is generation:
                            try:
                                async with websockets.connect(url, max_size=1024 * 1024) as cws:
                                    await cws.send(json.dumps({
                                        "op": "host_ctrl",
                                        "code": code,
                                        "ctrl_token": ctrl_token,
                                    }))
                                    cack = json.loads(await asyncio.wait_for(cws.recv(), timeout=8))
                                    if cack.get("op") != "ready":
                                        return
                                    ctrl_ws_box[0] = cws
                                    try:
                                        async for cmsg in cws:
                                            if isinstance(cmsg, str) or len(cmsg) < 5:
                                                continue
                                            cpid = struct.unpack_from("<I", cmsg)[0]
                                            await handle_phone_binary(cpid, cmsg[4:])
                                    finally:
                                        if ctrl_ws_box[0] is cws:
                                            ctrl_ws_box[0] = None
                            except asyncio.CancelledError:
                                return
                            except Exception:
                                ctrl_ws_box[0] = None
                                await asyncio.sleep(1.5)

                    async def outbound() -> None:
                        while True:
                            if stream_fanout and len(uplink._live) == 1 and not uplink._control:
                                # Let sibling bridge coroutines woken in the same _flushed() tick deposit their frame.
                                await asyncio.sleep(0)
                            targets, frame = await uplink.get_batch()
                            valid = [
                                (pid, cli) for pid, cli in targets
                                if route_valid(pid, cli) and daemon._queued_frame_current(cli, frame)
                            ]
                            if not valid:
                                continue
                            if len(valid) == 1 and is_control_lane_frame(frame):
                                cws = ctrl_ws_box[0]
                                framed = struct.pack("<I", valid[0][0]) + frame
                                if cws is not None:
                                    try:
                                        await cws.send(framed)
                                        continue
                                    except Exception:
                                        if ctrl_ws_box[0] is cws:
                                            ctrl_ws_box[0] = None
                                await ws.send(framed)
                                continue
                            if stream_fanout and (len(valid) > 1 or (len(frame) >= COMPRESS_MIN_BYTES and not is_control_lane_frame(frame))):
                                await ws.send(pack_fanout([pid for pid, _ in valid], frame, compress=True))
                            else:
                                for pid, _ in valid:
                                    await ws.send(struct.pack("<I", pid) + frame)

                    async def bridge(phone_id: int, client) -> None:
                        try:
                            while True:
                                frame = await client.queue.get()
                                if frame is None:
                                    reason = client.failure or "Output overflow; reconnect"
                                    await disconnect(phone_id, reason, 1013 if "overflow" in reason.lower() else 4001)
                                    return
                                if not route_valid(phone_id, client):
                                    await disconnect(phone_id, "Relay authorization ended")
                                    return
                                uplink.put(phone_id, client, frame)
                                supplement = await daemon.snapshot_supplement(client, frame)
                                if supplement is not None and route_valid(phone_id, client):
                                    uplink.put(phone_id, client, supplement)
                        except asyncio.CancelledError:
                            return

                    async def monitor() -> None:
                        while True:
                            await asyncio.sleep(0.25)
                            for phone_id, (client, _job) in list(phones.items()):
                                if not route_valid(phone_id, client):
                                    await disconnect(phone_id, "Relay authorization ended")

                    task = asyncio.create_task(outbound())
                    guard = asyncio.create_task(monitor())
                    ctrl_task = asyncio.create_task(control_lane()) if ctrl_token else None
                    try:
                        async for message in ws:
                            if isinstance(message, str):
                                ctrl = json.loads(message)
                                phone_id = int(ctrl.get("id") or 0)
                                if ctrl.get("op") in {"register", "login", "rotate"}:
                                    reply = daemon.account_reply(ctrl)
                                    if reply.get("token"):
                                        await ws.send(json.dumps({"op": "tokens", "tokens": daemon.access_tokens()}))
                                    await ws.send(json.dumps(reply, ensure_ascii=False))
                                    continue
                                if ctrl.get("op") == "join":
                                    if phone_id <= 0 or phone_id > 0xffffffff:
                                        continue
                                    remove_route(phone_id, "Relay route replaced")
                                    delegated = "account" in ctrl or "expires" in ctrl
                                    key = f"relay-{slot}-{phone_id}"
                                    if delegated:
                                        attached = daemon.delegated_client(url, code, generation, phone_id, ctrl, key)
                                    else:
                                        phone_token = str(ctrl.get("token") or "")
                                        attached = (daemon.hub.attach(asyncio.Queue(QUEUE_FRAMES), key=key, token=phone_token)
                                                    if daemon.allowed(phone_token) else None)
                                        if attached is not None:
                                            attached.reliable = ctrl.get("reliable") is True
                                            attached.authorize = lambda client=attached: daemon.client_authorized(client)
                                            daemon.hub.ensure_owner(phone_token)
                                    if attached is None:
                                        if delegated:
                                            await ws.send(json.dumps({"op": "joined", "id": phone_id, "ok": False}))
                                        continue
                                    attached.relay_room = code
                                    attached.backpressure = lambda pid=phone_id: uplink.bulk_depth(pid)
                                    phones[phone_id] = (attached, asyncio.create_task(bridge(phone_id, attached)))
                                    LOGGER.info('relay_client_connected clients=%d', len(daemon.hub.clients))
                                    if delegated:
                                        await ws.send(json.dumps({"op": "joined", "id": phone_id, "ok": True}))
                                elif ctrl.get("op") == "leave":
                                    remove_route(phone_id)
                                elif flow_control and ctrl.get("op") == "pace":
                                    route = phones.get(phone_id)
                                    paused = ctrl.get("paused")
                                    if route is not None and type(paused) is bool and route_valid(phone_id, route[0]):
                                        daemon.hub.set_remote_paused(route[0], paused, ctrl.get("resync") is True)
                                continue
                            if len(message) < 5:
                                continue
                            phone_id = struct.unpack_from("<I", message)[0]
                            await handle_phone_binary(phone_id, message[4:])
                    finally:
                        if daemon._relay_generations.get(url) is generation:
                            daemon._relay_generations.pop(url, None)
                            daemon.relay_live.discard(url)
                            LOGGER.info('relay_disconnected server=%s', log_endpoint(url))
                        if daemon._relay_sockets.get(url) is ws:
                            daemon._relay_sockets.pop(url, None)
                        ctrl_ws_box[0] = None
                        daemon.publish_status()
                        for phone_id in list(phones):
                            remove_route(phone_id, "Host uplink disconnected")
                        task.cancel()
                        guard.cancel()
                        if ctrl_task is not None:
                            ctrl_task.cancel()
                        await asyncio.gather(*(t for t in (task, guard, ctrl_task) if t is not None), return_exceptions=True)
                except asyncio.CancelledError:
                    # Cancellation is an intentional host shutdown. Close before the client
                    # context manager interprets the exception as an internal error (1011).
                    await ws.close(code=1000, reason='Host uplink stopped')
                    raise
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            close_code = getattr(getattr(exc, 'rcvd', None), 'code', None)
            LOGGER.warning('relay_retry server=%s error=%s close_code=%s errno=%s retry_seconds=2',
                           log_endpoint(url), type(exc).__name__, close_code, getattr(exc, 'errno', None))
            await asyncio.sleep(2)


async def log_daemon_status(daemon: Daemon, interval: float = 15) -> None:
    """An event-loop heartbeat uses metadata only; it never reads a PTY."""
    started = time.monotonic()
    while True:
        if daemon.file_receiver is not None:
            await daemon._sidecar_io(daemon.file_receiver.expire)
        daemon.hub.save_terminal_memory()
        LOGGER.info('heartbeat uptime_seconds=%d windows=%d terminals=%d clients=%d relays_online=%d relays_configured=%d',
                    int(time.monotonic()-started), len(daemon.hub.windows), len(daemon.hub.sessions),
                    len(daemon.hub.clients), len(daemon.relay_live), len(daemon.relay_targets))
        await asyncio.sleep(interval)


def configure_direct_routes(daemon: Daemon, explicit_peer: Path | None, stun_servers) -> None:
    """Configure the startup opt-in without making Direct a Relay dependency."""
    installed_stun = os.environ.get('SUPERMONO_DIRECT_STUN_SERVERS')
    if explicit_peer is None and not installed_stun:
        return
    try:
        from .direct_routes import DirectRoutes

        if explicit_peer is None:
            if not getattr(sys, 'frozen', False):
                raise ValueError('bundled_direct_responder_unavailable')
            peer = Path(sys.executable).with_name('sma-direct.exe')
            if peer.is_symlink() or getattr(peer, 'is_junction', lambda: False)():
                raise ValueError('invalid_bundled_direct_responder')
            stun_servers = json.loads(installed_stun)
            if not isinstance(stun_servers, list):
                raise ValueError('invalid_installed_direct_stun')
        else:
            peer = explicit_peer
        daemon.direct_routes = DirectRoutes(daemon, peer, stun_servers)
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        LOGGER.warning('direct_unavailable error=%s', type(error).__name__)


def main() -> None:
    global STATE
    parser = argparse.ArgumentParser(description="SuperMonoAgent host")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=6769)
    parser.add_argument("--relay", default="", help="ws://relay:6770, outbound only")
    parser.add_argument("--code", default="")
    credentials = parser.add_mutually_exclusive_group()
    credentials.add_argument("--token", default=None, help="Set and save this host's owner token; default reads private token.txt then the saved token")
    credentials.add_argument("--token-file", metavar="PATH", help="Read and save the host owner token from a private file")
    parser.add_argument("--state-dir", help="Isolated state directory; ignores global token-file defaults unless --token-file is explicit")
    parser.add_argument("--receive-dir", help="Preset folder for received clipboard files; defaults to the state directory's received-files folder")
    parser.add_argument("--no-relay", action="store_true", help="Do not load saved outbound relays")
    parser.add_argument('--direct-peer', type=Path, help='Explicit optional WebRTC responder executable')
    parser.add_argument('--direct-stun', default=[], action='append', help='Opt-in STUN URI for the WebRTC responder')
    log_window = parser.add_mutually_exclusive_group()
    log_window.add_argument('--log-window', dest='log_window', action='store_true', default=None, help='Open the independent scrolling daemon log window')
    log_window.add_argument('--no-log-window', dest='log_window', action='store_false', help='Keep file logs without opening a window')
    transport_options(parser)
    parser.add_argument('--relay-owner-secret', default='', help='Distinct enrolled relay room owner secret')
    binding = parser.add_mutually_exclusive_group()
    binding.add_argument('--bind-relay-account', metavar='ACCOUNT_ID', help='Bind one relay account to a local terminal owner, then exit')
    binding.add_argument('--unbind-relay-account', metavar='ACCOUNT_ID', help='Remove one local relay account binding, then exit')
    parser.add_argument('--relay-local-account', metavar='EMAIL', help='Explicit local account owner for --bind-relay-account; default is the local host owner')
    args = parser.parse_args()
    context = tls_context(args.tls_cert, args.tls_key)
    if not loopback(args.host) and not context and not (args.reverse_proxy_tls and args.allowed_origin and all(origin.startswith('https://') for origin in args.allowed_origin)):
        parser.error('Public serving requires TLS or --reverse-proxy-tls with --allowed-origin')
    if args.code:
        try:
            _new_room_name(args.code)
        except ValueError as exc:
            parser.error(str(exc))
    if args.state_dir:
        STATE = Path(args.state_dir).resolve()
        os.environ["SUPERMONO_STATE_DIR"] = str(STATE)
    metadata_operation = bool(args.bind_relay_account or args.unbind_relay_account)
    effective_token = args.token
    try:
        from .token_config import read_default_token
        if args.token_file is not None:
            effective_token = read_default_token(args.token_file, state_dir=STATE)
            if not effective_token:
                parser.error('Token file does not exist or contains no token')
        elif args.token is None and not args.state_dir and not metadata_operation:
            effective_token = read_default_token(None, state_dir=STATE) or None
    except ValueError as exc:
        parser.error(str(exc))
    if effective_token is not None and not metadata_operation:
        # A second host must not replace the running host's saved credential
        # before discovering that its listening port is already occupied.
        family = socket.AF_INET6 if ':' in args.host else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.bind((args.host, args.port))
        except OSError:
            parser.error('Host address/port is unavailable; the saved token was not changed')
    try:
        token = load_token(effective_token)
    except ValueError as exc:
        parser.error(str(exc))
    if args.bind_relay_account or args.unbind_relay_account:
        if not args.relay or not args.code:
            parser.error('Relay account binding requires explicit --relay URL and --code ROOM')
        owner = token
        if args.relay_local_account:
            user = Accounts(STATE / 'accounts.json')._user(args.relay_local_account)
            if user is None or not user.get('token'):
                parser.error('Unknown local account owner')
            owner = str(user['token'])
        try:
            RelayBindings(STATE / 'relay-bindings.json').bind(
                args.relay, args.code, args.bind_relay_account or args.unbind_relay_account,
                owner if args.bind_relay_account else None,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print('Local relay account binding saved; running hosts reload within one second.')
        return
    targets = [] if args.no_relay else load_relays()
    existing = None
    if args.relay:
        requested = clean_relays([{"url": args.relay, "code": "lookup"}])
        if requested:
            existing = next((item for item in clean_relays(targets) if item["url"] == requested[0]["url"]), None)
    try:
        code = load_code(args.code) if args.code else existing["code"] if existing else load_code()
    except ValueError as exc:
        parser.error(str(exc))
    daemon = Daemon(token)
    if args.receive_dir:
        daemon.receive_dir = Path(args.receive_dir).absolute()
    daemon.allowed_origins = args.allowed_origin
    if args.relay:
        selected = {**(existing or {}), "name": (existing or {}).get("name") or args.relay, "url": args.relay, "code": code}
        if args.relay_owner_secret:
            selected["owner_secret"] = args.relay_owner_secret
        targets = [selected, *targets]
    daemon.relay_targets = clean_relays(targets)
    if args.relay:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / 'relays.json').write_text(json.dumps(daemon.relay_targets), encoding='utf-8')

    async def run() -> None:
        daemon.hub.attach_loop(asyncio.get_running_loop())
        configure_direct_routes(daemon, args.direct_peer, args.direct_stun)
        daemon.sync_relays()
        heartbeat = None
        try:
            async with serve(
                daemon.handle_socket, args.host, args.port, process_request=daemon.serve_http,
                ssl=context, max_size=1024 * 1024, ping_interval=25, ping_timeout=25,
            ):
                LOGGER.info('daemon_listening address=%s port=%d room=%s', args.host, args.port, code)
                for item in daemon.relay_targets:
                    LOGGER.info('relay_configured server=%s room=%s', log_endpoint(item['url']), item['code'])
                # The main workspace owns the consolidated monitor. Never pop
                # a console for each host; the console remains an explicit CLI tool.
                show_logs = args.log_window is True
                if show_logs:
                    from .daemon_logs import open_log_window
                    try:
                        if not open_log_window(STATE):
                            LOGGER.warning('log_window_unavailable reason=launch_failed')
                    except OSError as error:
                        LOGGER.warning('log_window_unavailable error=%s', type(error).__name__)
                heartbeat = asyncio.create_task(log_daemon_status(daemon))
                await asyncio.Future()
        finally:
            jobs = [task for task, _code in daemon._uplinks.values()]
            if heartbeat is not None: jobs.append(heartbeat)
            for task in jobs: task.cancel()
            if jobs: await asyncio.gather(*jobs, return_exceptions=True)
            await daemon.close_sidecars()

    from .daemon_logs import configure_logging, shutdown_logging
    logger = configure_logging(STATE, secrets=[token, *[item.get('owner_secret', '') for item in daemon.relay_targets]])
    LOGGER.info('daemon_start pid=%d machine=%s address=%s port=%d', os.getpid(), default_machine(), args.host, args.port)
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        LOGGER.info('daemon_interrupted')
    except Exception as error:
        LOGGER.error('daemon_failed error=%s errno=%s winerror=%s', type(error).__name__, getattr(error, 'errno', None), getattr(error, 'winerror', None))
        raise
    finally:
        LOGGER.info('daemon_stopped')
        shutdown_logging(logger)


if __name__ == "__main__":
    main()
