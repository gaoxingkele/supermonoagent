"""Windows own CLI sessions. A direct client receives the CLI it is viewing. A relay client receives every open window."""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .protocol import (
    CAPABILITIES,
    OP_HELLO_OK,
    OP_OUTPUT,
    OP_SESSIONS,
    OP_SNAPSHOT,
    OP_TASK_EVENT,
    ProtocolError,
    fit_payload,
    pack,
    pack_feed,
    pack_json,
)
from .pty import PtyClosed, PtyCloseError, WinPty, default_cwd, shell_command
from .pump import FullRepaintDeduplicator, OutputPump
from .history_context import pack_history_context
from .session_memory import (
    InputCommandTracker,
    TerminalMemoryStore,
    classify_submitted_command,
    extract_cwd_from_output,
)
from .task_events import DEFAULT_SUMMARY, TaskEventStore, TaskStateDetector


@dataclass
class Session:
    id: str
    window_id: str
    shell: str
    cwd: str
    pty: object
    pump: OutputPump = field(default_factory=OutputPump)
    repaint_filter: FullRepaintDeduplicator = field(default_factory=FullRepaintDeduplicator)
    stop: threading.Event = field(default_factory=threading.Event)
    resize_owner: str | None = None
    cols: int = 100
    rows: int = 28
    io_lock: threading.Lock = field(default_factory=threading.Lock)
    task_detector: TaskStateDetector = field(default_factory=TaskStateDetector)
    process_generation: str = field(default_factory=lambda: secrets.token_hex(16))
    journal_id: str | None = None
    journal_error: str | None = None
    interaction_mode: str = 'native'
    provider: str = ''
    managed_snapshot: Callable | None = field(default=None, repr=False)
    worker: dict | None = field(default=None, repr=False)
    reader_done: threading.Event = field(default_factory=threading.Event, repr=False)
    last_cwd: str = ""
    last_command: str = ""
    input_tracker: InputCommandTracker = field(default_factory=InputCommandTracker, repr=False)


@dataclass
class Group:
    id: str
    name: str
    channel: str
    owner: str = ""


@dataclass
class Window:
    id: str
    title: str
    group_id: str = "default"
    sessions: dict[str, Session] = field(default_factory=dict)
    focused: str | None = None
    tab_theme: str = ""


@dataclass
class Client:
    key: str
    queue: asyncio.Queue
    window_id: str | None = None
    session_id: str | None = None
    channel: str = ""
    token: str = ""
    multiplex: bool = False
    reliable: bool = False
    history_context: bool = False
    history_resume: bool = False
    history_chunks: bool = False
    conversation_journal: bool = False
    managed_conversation: bool = False
    managed_events: bool = False
    bot_worker: bool = False
    coordinator: bool = False
    native_local: bool = False
    direct_webrtc: bool = False
    relay_room: str = ""
    managed_after: dict[str, int | None] = field(default_factory=dict)
    subscriptions: set[str] = field(default_factory=set)
    failure: str = ""
    feed_offsets: dict[str, int] = field(default_factory=dict)
    delegated: bool = False
    authorize: Callable[[], bool] | None = field(default=None, repr=False)
    task_subscribed: bool = False
    pending_replays: set[str] = field(default_factory=set)
    pending_replay_order: deque[str] = field(default_factory=deque)
    history_after: dict[str, dict[str, int | str]] = field(default_factory=dict)
    replay_handle: asyncio.TimerHandle | None = field(default=None, repr=False)
    resync_pending: set[str] = field(default_factory=set)
    resync_handle: asyncio.TimerHandle | None = field(default=None, repr=False)
    remote_paused: bool = False
    chunk_queues: dict[str, deque[bytes]] = field(default_factory=dict)
    chunk_tails: dict[str, tuple[str, int, int]] = field(default_factory=dict)
    chunk_order: deque[str] = field(default_factory=deque)
    chunk_handle: asyncio.TimerHandle | None = field(default=None, repr=False)
    backpressure: Callable[[], int] | None = field(default=None, repr=False)


DEFAULT_PRESETS = (
    {"id": "powershell", "label": "PowerShell", "command": "powershell", "shortcut": "Ctrl+Alt+1"},
    {"id": "pwsh", "label": "pwsh", "command": "pwsh", "shortcut": "Ctrl+Alt+2"},
    {"id": "cmd", "label": "cmd", "command": "cmd", "shortcut": "Ctrl+Alt+3"},
    {"id": "claude", "label": "claude", "command": "claude", "shortcut": "Ctrl+Alt+4"},
    {"id": "codex", "label": "codex", "command": "codex", "shortcut": "Ctrl+Alt+5"},
)

TAB_THEMES = frozenset({"ink", "red", "blue", "green", "purple", "amber", "cyan"})


def _desktop_path() -> Path:
    return Path(os.environ.get("SUPERMONO_STATE_DIR") or Path.home() / ".supermonoagent") / "desktop.json"


_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")
_PROMPT = re.compile(r"(?:PS [^>]{0,80}>|[A-Za-z]:\\[^>]{0,80}>|[$#] )(.+)$")


def short_title(shell: str, raw: bytes) -> str:
    """Shell name plus the latest command or a short line from the screen."""
    name = (shell or "cli").strip().split()[0] or "cli"
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    if name.lower().endswith(".exe"):
        name = name[:-4]
    text = _ANSI.sub("", raw.decode("utf-8", "replace"))
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    lines = [line for line in lines if line]
    command = ""
    for line in lines:
        match = _PROMPT.search(line)
        if match and match.group(1).strip():
            command = match.group(1).strip()
    snippet = command
    if not snippet:
        for line in reversed(lines):
            if line.endswith(">") or line.endswith("$") or line.endswith("#"):
                continue
            snippet = line
            break
    snippet = snippet[:18].strip()
    if snippet:
        return f"{name} · {snippet}"[:40]
    return name[:40]


HISTORY_CHUNK_BYTES = 32 * 1024
CHUNK_INFLIGHT_LIMIT = 4


class Hub:
    def __init__(self, pty_factory=None) -> None:
        self.pty_factory = pty_factory
        self.windows: dict[str, Window] = {}
        self.sessions: dict[str, Session] = {}
        self._closing_sessions: dict[tuple[str, str], asyncio.Task] = {}
        self.clients: dict[str, Client] = {}
        self.groups: dict[str, Group] = {}
        self.presets: list[dict] = [dict(item) for item in DEFAULT_PRESETS]
        self.persist = False
        self._window_no = 0
        self.task_events = TaskEventStore()
        self.loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._seq = 0
        self.default_owner = ""
        self.journals = None
        self.journal_factory = None
        self.managed_service = None
        self.decorate_catalog = None
        self.machine = ""
        self.project = "默认"
        self.terminal_memory: TerminalMemoryStore | None = None
        self._memory_lock = threading.Lock()
        self._pending_memory_entries: list[dict] | None = None
        self._memory_saving = False
        self._ensure_default()

    def set_identity(self, machine: str, project: str) -> None:
        """Name this computer and the one project it belongs to. Windows stay here."""
        self.machine = str(machine or "")[:40]
        self.project = str(project or "默认")[:40] or "默认"
        if self.terminal_memory is not None:
            self.terminal_memory.machine = self.machine or self.terminal_memory.machine

    def _observe_input(self, session: Session, data: bytes) -> None:
        try:
            current_cwd = session.last_cwd or session.cwd
            changed = False
            for line in session.input_tracker.feed(data):
                new_cwd, tool_cmd = classify_submitted_command(current_cwd, line)
                if new_cwd and new_cwd != session.last_cwd:
                    session.last_cwd = new_cwd
                    current_cwd = new_cwd
                    changed = True
                if tool_cmd and tool_cmd != session.last_command:
                    session.last_command = tool_cmd
                    changed = True
            if changed:
                self.save_terminal_memory()
        except Exception:
            pass

    def _write_terminal_memory(self, entries: list[dict], *, force: bool = False) -> None:
        try:
            with self._memory_lock:
                if self.terminal_memory is None:
                    self.terminal_memory = TerminalMemoryStore(machine=self.machine)
                elif self.machine:
                    self.terminal_memory.machine = self.machine
                store = self.terminal_memory
            store.save(entries, force=force)
        except Exception:
            pass

    def _drain_terminal_memory(self) -> None:
        while True:
            with self._memory_lock:
                entries = self._pending_memory_entries
                if entries is None:
                    self._memory_saving = False
                    return
                self._pending_memory_entries = None
            self._write_terminal_memory(entries, force=False)

    def save_terminal_memory(self, *, force: bool = False) -> None:
        if not self.persist and not force:
            return
        try:
            entries = []
            for window in list(self.windows.values()):
                for session in list(window.sessions.values()):
                    entries.append({
                        "window_id": window.id,
                        "window_title": window.title,
                        "session_id": session.id,
                        "shell": session.shell,
                        "cwd": session.last_cwd or session.cwd,
                        "tool": session.task_detector.app or session.provider or "",
                        "command": session.last_command,
                    })
            if not entries:
                return
            if force or self.loop is None:
                self._write_terminal_memory(entries, force=force)
                return
            start_worker = False
            with self._memory_lock:
                self._pending_memory_entries = entries
                if not self._memory_saving:
                    self._memory_saving = True
                    start_worker = True
            if start_worker:
                threading.Thread(
                    target=self._drain_terminal_memory,
                    name="sma-terminal-memory",
                    daemon=True,
                ).start()
        except Exception:
            pass

    def attach_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        if self.journals is None and self.journal_factory is not None:
            self.journal_factory()
        if self.journals is not None:
            self.journals.start_background(loop)

    def attach(self, queue: asyncio.Queue, key: str | None = None, token: str = "") -> Client:
        with self._lock:
            self._seq += 1
            client = Client(key or f"c{self._seq}", queue, token=token)
            self.clients[client.key] = client
            return client

    def detach(self, key: str) -> None:
        released = False
        with self._lock:
            client = self.clients.pop(key, None)
            if client is not None:
                client.pending_replays.clear()
                client.pending_replay_order.clear()
                client.history_after.clear()
                if client.replay_handle is not None:
                    client.replay_handle.cancel()
                    client.replay_handle = None
                client.resync_pending.clear()
                if client.resync_handle is not None:
                    client.resync_handle.cancel()
                    client.resync_handle = None
                self._clear_chunks(client)
            for session in self.sessions.values():
                if session.resize_owner == key:
                    session.resize_owner = None
                    released = True
        if released:
            self._catalog()

    def summary(self, owner: str | None = None, *, history_context: bool = False) -> dict:
        groups = list(self.groups.values())
        if owner is not None:
            groups = [group for group in groups if group.owner == owner]
        owned = {group.id for group in groups}
        windows = [window for window in self.windows.values() if owner is None or window.group_id in owned]
        return {
            "capabilities": {**CAPABILITIES, **({'conversation_journal': 1} if self.journals is not None else {}),
                             **({'managed_conversation': 1} if self.managed_service is not None else {})},
            "windows": [
                {
                    "id": window.id,
                    "title": window.title,
                    "tab_theme": window.tab_theme,
                    "group": window.group_id,
                    "focused": window.focused,
                    "sessions": [
                        {"id": item.id, "shell": item.shell, "cwd": item.cwd, "process_generation": item.process_generation,
                         **({'journal_id': item.journal_id} if item.journal_id else {}),
                         **({'journal_error': item.journal_error} if item.journal_error else {}),
                         **({'interaction_mode': 'managed', 'provider': item.provider,
                             'managed_state': (item.managed_snapshot() if item.managed_snapshot else {}).get('state', 'starting')}
                            if item.interaction_mode == 'managed' else {}),
                         **({'worker': dict(item.worker)} if item.worker is not None else {}),
                         **({"output_age_ms": item.pump.output_age_ms()} if history_context else {}),
                         **({"agent": item.task_detector.app} if item.task_detector.app else {})}
                        for item in window.sessions.values()
                    ],
                }
                for window in windows
            ],
            "groups": [
                {"id": group.id, "name": group.name, "channel": group.channel}
                for group in groups
            ],
            "presets": self.presets,
            "machine": self.machine,
            "project": self.project,
        }

    def load_desktop(self) -> None:
        """Read group names and command presets. Tests leave persist off."""
        self.persist = True
        path = _desktop_path()
        if not path.exists():
            self._save()
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        groups: dict[str, Group] = {}
        for item in data.get("groups") or []:
            if not isinstance(item, dict):
                continue
            gid = str(item.get("id") or "")
            if not gid:
                continue
            groups[gid] = Group(
                id=gid,
                name=str(item.get("name") or gid)[:40],
                channel=str(item.get("channel") or gid)[:40],
                owner=str(item.get("owner") or self.default_owner),
            )
        if groups:
            self.groups = groups
            self._ensure_default()
        presets = []
        for item in data.get("presets") or []:
            preset = self._clean_preset(item)
            if preset:
                presets.append(preset)
        if presets:
            self.presets = presets

    def _ensure_default(self) -> None:
        if "default" not in self.groups:
            self.groups["default"] = Group("default", "默认", "default", self.default_owner)
        elif not self.groups["default"].owner and self.default_owner:
            self.groups["default"].owner = self.default_owner

    def ensure_owner(self, owner: str) -> Group:
        owned = [group for group in self.groups.values() if group.owner == owner]
        for group in owned:
            if group.id == "default":
                return group
        if owned:
            return owned[0]
        if owner == self.default_owner and "default" not in self.groups:
            group = Group("default", "默认", "default", owner)
        else:
            group = Group(secrets.token_hex(3), "默认", self._unique_channel("默认"), owner)
        self.groups[group.id] = group
        self._save()
        return group

    def owns(self, token: str, window_id: str) -> bool:
        window = self.windows.get(window_id)
        if window is None:
            return False
        group = self.groups.get(window.group_id)
        return group is not None and group.owner == token

    def _save(self) -> None:
        if not self.persist:
            return
        path = _desktop_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "groups": [
                {"id": group.id, "name": group.name, "channel": group.channel, "owner": group.owner}
                for group in self.groups.values()
            ],
            "presets": self.presets,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _unique_channel(self, text: str, keep: str | None = None) -> str:
        raw = "".join(ch if ch not in "\0\r\n\t " else "-" for ch in (text or "").strip())
        base = raw.strip("-")[:40] or "ch"
        used = {group.channel for gid, group in self.groups.items() if gid != keep}
        if base not in used:
            return base
        number = 2
        while f"{base}-{number}" in used:
            number += 1
        return f"{base}-{number}"

    def _clean_preset(self, item) -> dict | None:
        if not isinstance(item, dict):
            return None
        command = str(item.get("command") or "").strip()
        label = str(item.get("label") or command).strip()
        if not command or not label:
            return None
        shortcut = str(item.get("shortcut") or "").strip()[:40]
        preset_id = str(item.get("id") or "").strip() or secrets.token_hex(3)
        return {"id": preset_id[:40], "label": label[:40], "command": command[:240], "shortcut": shortcut}

    def add_group(self, name: str, channel: str | None = None, owner: str = "") -> Group:
        self.ensure_owner(owner)
        label = (name or "").strip()[:40] or "分组"
        group = Group(
            id=secrets.token_hex(3),
            name=label,
            channel=self._unique_channel(channel or label),
            owner=owner,
        )
        self.groups[group.id] = group
        self._save()
        self._catalog()
        return group

    def rename_group(self, group_id: str, name: str | None, channel: str | None, owner: str | None = None) -> None:
        group = self.groups.get(group_id or "")
        if group is None or (owner is not None and group.owner != owner):
            return
        if name and name.strip():
            group.name = name.strip()[:40]
        if channel and channel.strip():
            group.channel = self._unique_channel(channel, keep=group.id)
        self._save()
        self._catalog()

    def delete_group(self, group_id: str, owner: str | None = None) -> None:
        group = self.groups.get(group_id or "")
        if group is None or group_id == "default":
            return
        if owner is not None and group.owner != owner:
            return
        token = group.owner
        self.groups.pop(group_id, None)
        home = self.ensure_owner(token).id
        for window in self.windows.values():
            if window.group_id == group_id:
                window.group_id = home
        self._save()
        self._catalog()

    def rename_window(self, window_id: str, title: str) -> None:
        window = self.windows.get(window_id or "")
        label = (title or "").strip()[:40]
        if window is None or not label:
            return
        window.title = label
        self._catalog()
        self.save_terminal_memory()

    def autotitle(self, window_id: str) -> None:
        window = self.windows.get(window_id or "")
        if window is None:
            return
        session = window.sessions.get(window.focused or "")
        if session is None and window.sessions:
            session = next(iter(window.sessions.values()))
        if session is None:
            return
        window.title = short_title(session.shell, session.pump.snapshot())
        self._catalog()
        self.save_terminal_memory()

    def set_tab_theme(self, window_id: str, theme: str) -> None:
        window = self.windows.get(window_id)
        if window is None or (theme and theme not in TAB_THEMES):
            return
        window.tab_theme = theme
        self._catalog()

    def move_window(self, window_id: str, group_id: str, owner: str | None = None) -> None:
        window = self.windows.get(window_id or "")
        target = self.groups.get(group_id or "")
        if window is None or target is None:
            return
        if owner is not None and (not self.owns(owner, window.id) or target.owner != owner):
            return
        window.group_id = group_id
        self._catalog()

    def save_presets(self, items) -> None:
        cleaned = []
        for item in items or []:
            preset = self._clean_preset(item)
            if preset:
                cleaned.append(preset)
        if not cleaned:
            return
        self.presets = cleaned
        self._save()
        self._catalog()

    def subscribe(self, client: Client, channel: str) -> None:
        channel = str(channel or "")
        if not any(group.channel == channel and group.owner == client.token for group in self.groups.values()):
            return
        client.channel = channel
        session = self.sessions.get(client.session_id or "")
        if session is not None and self._channel_ok(client, session):
            self._send_snapshot(client, session)

    def open_window(self, title: str | None = None, group_id: str | None = None, owner: str = "") -> Window:
        home = self.ensure_owner(owner)
        chosen = group_id if group_id in self.groups and self.groups[group_id].owner == owner else home.id
        self._window_no += 1
        label = (title or "").strip()[:40] or f"窗口 {self._window_no}"
        window = Window(
            id=secrets.token_hex(3),
            title=label,
            group_id=chosen,
        )
        self.windows[window.id] = window
        self._catalog()
        return window

    def open_cli(self, window_id: str, shell: str, cwd: str | None = None) -> Session:
        if self.loop is None:
            raise RuntimeError("loop is not attached")
        window = self.windows.get(window_id)
        if window is None:
            raise KeyError(window_id)
        workdir = cwd or default_cwd()
        pty = self._spawn(shell, workdir)
        session = Session(
            id=secrets.token_hex(4),
            window_id=window.id,
            shell=shell,
            cwd=workdir,
            pty=pty,
            last_cwd=workdir,
        )
        session.pump.mark_grid(session.cols, session.rows)
        if self.journals is not None:
            try:
                group = self.groups[window.group_id]
                session.journal_id = self.journals.open_session(session,
                    owner_scope=self.journals.owner_scope(group.owner), room=group.channel,
                    title=window.title)
            except Exception:
                # Optional storage must never prevent an authorized CLI launch.
                session.journal_error = 'storage_unavailable'
        with self._lock:
            window.sessions[session.id] = session
            window.focused = session.id
        self.sessions[session.id] = session
        threading.Thread(target=self._read, args=(session,), name=f"pty-{session.id}", daemon=True).start()
        self._catalog()
        self.save_terminal_memory()
        return session

    def add_managed_session(self, session: Session, *, group_id: str, title: str) -> None:
        """Publish a pre-journaled independent session; never spawn a native CLI."""
        if self.loop is None or session.interaction_mode != 'managed':
            raise ValueError('Invalid managed session')
        if session.window_id in self.windows or session.id in self.sessions or group_id not in self.groups:
            raise ValueError('Managed session already exists')
        session.pump.mark_grid(session.cols, session.rows)
        window = Window(session.window_id, title[:40], group_id,
                        sessions={session.id: session}, focused=session.id)
        with self._lock:
            self.windows[window.id] = window
            self.sessions[session.id] = session
        threading.Thread(target=self._read, args=(session,), name=f'pty-{session.id}', daemon=True).start()
        self._catalog()

    def select(self, client: Client, window_id: str) -> None:
        window = self.windows.get(window_id)
        if window is None or not self.owns(client.token, window.id):
            return
        with self._lock:
            client.window_id = window.id
            client.session_id = window.focused
        self._send(client, self._feed_snapshot(client))

    def focus(self, client: Client, session_id: str) -> None:
        session = self.sessions.get(session_id)
        if session is None or session.window_id != client.window_id or not self.owns(client.token, session.window_id):
            return
        with self._lock:
            client.session_id = session.id
        self._send_snapshot(client, session)

    def follow(self, client: Client, session_id: str) -> None:
        session = self.sessions.get(session_id)
        if session is None or not self.owns(client.token, session.window_id):
            return
        with self._lock:
            client.window_id = session.window_id
            client.session_id = session.id
        self._send_snapshot(client, session)

    def write(self, client: Client, data: bytes) -> None:
        session = self.view(client)
        if session is None or session.interaction_mode == 'managed' or not data:
            return
        with session.io_lock:
            if self.view(client) is session:
                session.repaint_filter.reset()
                session.pty.write(data)
                self._observe_input(session, data)

    def set_subscriptions(self, client: Client, session_ids: list[str], *, replay: bool = True,
                          history_after: dict | None = None) -> None:
        if not client.multiplex or client.failure:
            return
        ordered = [
            sid for sid in dict.fromkeys(session_ids)
            if isinstance(sid, str) and sid in self.sessions and self._channel_ok(client, self.sessions[sid])
        ]
        selected = set(ordered)
        added = selected - client.subscriptions
        removed = client.subscriptions - selected
        client.subscriptions = selected
        client.pending_replays.intersection_update(selected)
        client.pending_replay_order = deque(sid for sid in client.pending_replay_order if sid in client.pending_replays)
        client.history_after = {sid: cursor for sid, cursor in client.history_after.items() if sid in selected}
        if not client.pending_replays and client.replay_handle is not None:
            client.replay_handle.cancel()
            client.replay_handle = None
        client.resync_pending.intersection_update(selected)
        if not client.resync_pending and client.resync_handle is not None:
            client.resync_handle.cancel()
            client.resync_handle = None
        released = False
        for sid in removed:
            self._cancel_session_chunks(client, sid)
            client.feed_offsets.pop(sid, None)
            session = self.sessions.get(sid)
            if session is not None and session.resize_owner == client.key:
                session.resize_owner = None
                released = True
        for sid in (s for s in ordered if s in added):
            session = self.sessions[sid]
            # Keep interactive output batches short without one wakeup per read.
            session.pump.coalesce_s = min(session.pump.coalesce_s, 0.004)
            if replay:
                if client.history_resume and history_after and sid in history_after:
                    client.history_after[sid] = history_after[sid]
                self._queue_replay(client, session)
            else:
                client.feed_offsets[sid] = session.pump.position()
        if released:
            self._catalog()

    def refresh_subscriptions(self, client: Client, session_ids) -> None:
        """Replay snapshots for still-authorized open views without releasing their leases."""
        ordered = [
            sid for sid in dict.fromkeys(session_ids)
            if isinstance(sid, str) and sid in client.subscriptions
        ]
        for sid in ordered:
            session = self.subscribed_session(client, sid)
            if session is not None:
                client.history_after.pop(sid, None)
                self._queue_replay(client, session)

    def _queue_replay(self, client: Client, session: Session) -> None:
        """Defer replay identities, rather than filling the live output queue."""
        if client.failure or (client.authorize is not None and not client.authorize()):
            return
        limit = max(1, client.queue.maxsize // 2)
        if (not client.remote_paused and not client.pending_replays
                and (not client.queue.maxsize or client.queue.qsize() < limit)):
            self._send_snapshot(client, session)
            return
        if session.id not in client.pending_replays:
            client.pending_replays.add(session.id)
            client.pending_replay_order.append(session.id)
        if not client.remote_paused and client.replay_handle is None and self.loop is not None:
            client.replay_handle = self.loop.call_later(.004, self._drain_replays, client)

    def _drain_replays(self, client: Client) -> None:
        client.replay_handle = None
        if (client.failure or self.clients.get(client.key) is not client
                or (client.authorize is not None and not client.authorize())):
            client.pending_replays.clear()
            client.pending_replay_order.clear()
            client.history_after.clear()
            return
        limit = max(1, client.queue.maxsize // 2)
        while (not client.remote_paused and client.pending_replays
               and (not client.queue.maxsize or client.queue.qsize() < limit)):
            sid = None
            while client.pending_replay_order:
                candidate = client.pending_replay_order.popleft()
                if candidate in client.pending_replays:
                    sid = candidate
                    break
            if sid is None:
                sid = min(client.pending_replays)
            client.pending_replays.remove(sid)
            session = self.subscribed_session(client, sid)
            if session is not None:
                # Capture bytes and their position only when the bounded queue can
                # accept them. Live flushes for deferred sessions are covered here.
                self._send_snapshot(client, session)
            else:
                client.history_after.pop(sid, None)
        if not client.remote_paused and client.pending_replays and self.loop is not None:
            client.replay_handle = self.loop.call_later(.004, self._drain_replays, client)

    def set_remote_paused(self, client: Client, paused: bool, resync: bool = False) -> None:
        if self.clients.get(client.key) is not client:
            return
        client.remote_paused = paused
        if resync:
            client.resync_pending.update(client.subscriptions)
        if paused:
            for name in ('replay_handle', 'resync_handle', 'chunk_handle'):
                handle = getattr(client, name)
                if handle is not None:
                    handle.cancel()
                    setattr(client, name, None)
            return
        for name, pending, callback in (
                ('replay_handle', client.pending_replays, self._drain_replays),
                ('resync_handle', client.resync_pending, self._drain_resyncs),
                ('chunk_handle', client.chunk_order, self._drain_chunks)):
            if pending and getattr(client, name) is None and self.loop is not None:
                setattr(client, name, self.loop.call_later(.004, callback, client))

    def _pace_client(self, client: Client, session_id: str) -> bool:
        """Throttle stream delivery to a client whose queue is above the low-water mark.

        The pump ring retains every byte, so a skipped stream frame is recovered
        losslessly by a fresh snapshot once the client's queue drains. Without
        this, a UI busy parsing large snapshot replays backs its bounded queue
        into the reliable-client 1013 fail path and livelocks on reconnect.
        """
        if client.failure or (client.authorize is not None and not client.authorize()):
            return False
        maxsize = client.queue.maxsize
        if not client.remote_paused and (not maxsize or client.queue.qsize() < max(1, maxsize // 2)):
            return False
        client.resync_pending.add(session_id)
        if not client.remote_paused and client.resync_handle is None and self.loop is not None:
            client.resync_handle = self.loop.call_later(.004, self._drain_resyncs, client)
        return True

    def _drain_resyncs(self, client: Client) -> None:
        client.resync_handle = None
        if (client.failure or self.clients.get(client.key) is not client
                or (client.authorize is not None and not client.authorize())):
            client.resync_pending.clear()
            return
        limit = max(1, client.queue.maxsize // 2)
        while (not client.remote_paused and client.resync_pending
               and (not client.queue.maxsize or client.queue.qsize() < limit)):
            sid = min(client.resync_pending)
            client.resync_pending.remove(sid)
            session = self.subscribed_session(client, sid)
            if session is not None:
                # A snapshot supersedes the skipped stream bytes; the low-water
                # gate leaves headroom for state frames behind it.
                self._send_snapshot(client, session)
        if not client.remote_paused and client.resync_pending and self.loop is not None:
            client.resync_handle = self.loop.call_later(.004, self._drain_resyncs, client)

    def subscribed_session(self, client: Client, session_id: str) -> Session | None:
        if (client.failure or self.clients.get(client.key) is not client
                or (client.authorize is not None and not client.authorize())):
            return None
        session = self.sessions.get(session_id)
        if not client.multiplex or session_id not in client.subscriptions or session is None:
            return None
        return session if self._channel_ok(client, session) else None

    def write_session(self, client: Client, session_id: str, data: bytes) -> bool:
        session = self.subscribed_session(client, session_id)
        if session is None or session.interaction_mode == 'managed' or not data:
            return False
        with session.io_lock:
            if self.subscribed_session(client, session_id) is not session:
                return False
            session.repaint_filter.reset()
            session.pty.write(data)
            self._observe_input(session, data)
        return True

    def resize_session(self, client: Client, session_id: str, cols: int, rows: int, take_control: bool = False) -> bool:
        session = self.subscribed_session(client, session_id)
        if session is None:
            return False
        with session.io_lock:
            if self.subscribed_session(client, session_id) is not session:
                return False
            if session.resize_owner not in {None, client.key} and not take_control:
                return False
            cols, rows = self._terminal_size(cols, rows)
            changed = (session.cols, session.rows, session.resize_owner) != (cols, rows, client.key)
            dimensions_changed = (session.cols, session.rows) != (cols, rows)
            if dimensions_changed:
                session.repaint_filter.reset()
                session.pump.begin_resize()
                session.pty.resize(cols, rows)
                session.cols, session.rows = cols, rows
                session.pump.mark_grid(cols, rows)
            if self.clients.get(client.key) is not client:
                if dimensions_changed:
                    self._catalog()
                return False
            session.resize_owner = client.key
            session.cols, session.rows = cols, rows
        if changed:
            self._catalog()
        return True

    @staticmethod
    def _terminal_size(cols: int, rows: int) -> tuple[int, int]:
        return max(2, min(cols, 500)), max(1, min(rows, 200))

    def controls(self, client: Client) -> dict:
        return {
            sid: {"cols": session.cols, "rows": session.rows, "owner": session.resize_owner == client.key,
                  "busy": session.resize_owner not in {None, client.key},
                  **({"history_epoch": session.pump.history_context()['epoch']} if client.history_context else {}),
                  **({"history_end": session.pump.position()} if client.history_chunks else {})}
            for sid in client.subscriptions
            if (session := self.sessions.get(sid)) is not None and self._channel_ok(client, session)
        }

    def resize(self, client: Client, cols: int, rows: int) -> None:
        session = self.view(client)
        if session is None:
            return
        with session.io_lock:
            if session.resize_owner is not None and session.resize_owner != client.key:
                return
            cols, rows = self._terminal_size(cols, rows)
            changed = (session.cols, session.rows) != (cols, rows)
            if changed:
                session.repaint_filter.reset()
                session.pump.begin_resize()
                session.pty.resize(cols, rows)
                session.cols, session.rows = cols, rows
                session.pump.mark_grid(cols, rows)
        if changed:
            self._catalog()

    @staticmethod
    def _close_pty(session: Session) -> None:
        try:
            result = session.pty.close()
        except Exception as error:
            raise PtyCloseError("process_still_alive") from error
        if result is False:
            raise PtyCloseError("process_still_alive")

    async def end_native_session(self, session: Session) -> None:
        """Wait for the exact source PTY off the event loop; share concurrent requests."""
        if session.interaction_mode == 'managed':
            raise ValueError("managed_requires_own_close")
        key = (session.id, session.process_generation)
        job = self._closing_sessions.get(key)
        if job is None:
            async def end():
                try:
                    await asyncio.to_thread(self._close_pty, session)
                    self._forget_session(session)
                finally:
                    self._closing_sessions.pop(key, None)
            job = asyncio.create_task(end())
            # The request socket can disappear before its shielded close finishes.
            job.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            self._closing_sessions[key] = job
        await asyncio.shield(job)

    def close_session(self, session_id: str, expected: Session | None = None) -> None:
        # The reader may report EOF while an explicit close awaits process exit.
        session = self.sessions.get(session_id)
        if (session is not None and (expected is None or expected is session)
                and (session_id,session.process_generation) not in self._closing_sessions):
            self._close_pty(session)
            self._forget_session(session)

    def _forget_session(self, session: Session) -> None:
        session_id = session.id
        if self.sessions.get(session_id) is not session:
            return
        self.sessions.pop(session_id)
        events = getattr(self.managed_service, 'events', None)
        if session.interaction_mode == 'managed' and events is not None:
            events.forget(session)
        session.stop.set()
        window = self.windows.get(session.window_id)
        watchers = []
        with self._lock:
            if window is not None:
                window.sessions.pop(session_id, None)
                if window.focused == session_id:
                    window.focused = next(iter(window.sessions), None)
                remove_managed_window = session.interaction_mode == 'managed' and not window.sessions
                if remove_managed_window:
                    self.windows.pop(window.id, None)
                for client in self.clients.values():
                    client.subscriptions.discard(session_id)
                    client.managed_after.pop(session_id, None)
                    client.pending_replays.discard(session_id)
                    client.resync_pending.discard(session_id)
                    self._cancel_session_chunks(client, session_id)
                    client.feed_offsets.pop(session_id, None)
                    client.history_after.pop(session_id, None)
                    if client.session_id == session_id:
                        client.session_id = window.focused
                        if remove_managed_window and client.window_id == window.id:
                            client.window_id = None
                        watchers.append(client)
        for client in watchers:
            self._send(client, self._feed_snapshot(client))
            self._send(client, self._hello(client))
        self._catalog()

    def close_window(self, window_id: str) -> None:
        window = self.windows.get(window_id)
        if window is None:
            return
        for session_id in list(window.sessions):
            self.close_session(session_id)
        if window.sessions or self.windows.get(window_id) is not window:
            return
        self.windows.pop(window_id)
        affected = []
        with self._lock:
            for client in self.clients.values():
                if client.window_id == window_id:
                    client.window_id = None
                    client.session_id = None
                    affected.append(client)
        self._catalog()
        for client in affected:
            self._send(client, pack(OP_SNAPSHOT, b""))
            self._send(client, self._hello(client))

    def snapshot(self, client: Client) -> bytes:
        session = self.view(client)
        if session is None:
            return b""
        return fit_payload(session.pump.snapshot(), snapshot=True)

    def view(self, client: Client) -> Session | None:
        with self._lock:
            return self._view_locked(client)

    def _spawn(self, shell: str, cwd: str):
        if self.pty_factory is not None:
            return self.pty_factory(shell, cwd)
        return WinPty(shell_command(shell), cwd)

    def _view_locked(self, client: Client) -> Session | None:
        if client.authorize is not None and not client.authorize():
            return None
        window = self.windows.get(client.window_id or "")
        if window is None or not self.owns(client.token, window.id):
            return None
        if client.session_id in window.sessions:
            return window.sessions[client.session_id]
        if window.focused in window.sessions:
            return window.sessions[window.focused]
        return None

    def _watched(self, session: Session) -> bool:
        with self._lock:
            return any(self._view_locked(client) is session for client in self.clients.values())

    def _watchers(self, session: Session) -> list[Client]:
        with self._lock:
            return [client for client in self.clients.values() if self._view_locked(client) is session]

    def _hello(self, client: Client) -> bytes:
        return pack_json(
            OP_HELLO_OK,
            {**self._client_summary(client), "selected": client.window_id or "", "session": client.session_id or "",
             **({"controls": self.controls(client)} if client.multiplex else {})},
        )

    def _emit_output(self, session: Session, chunk: bytes) -> None:
        if not chunk:
            return
        if self.journals is not None and session.journal_id:
            saved = self.journals.record_output(session, chunk)
            if not saved and session.interaction_mode == 'managed' and self.managed_service is not None:
                self.loop.call_soon_threadsafe(self.managed_service.capture_failed, session.id)
        # Observe fresh bytes before overflow/history coalescing, even when
        # no terminal viewer has subscribed to this session.
        if session.interaction_mode != 'managed':
            self.loop.call_soon_threadsafe(self._task_output, session.id, chunk)
        session.pump.remember(chunk)
        session.pump.stage(
            chunk,
            self.loop,
            lambda data, overflow, sid=session.id: self._flushed(sid, data, overflow),
        )

    def _arm_repaint_flush(self, session: Session, gen: int) -> None:
        if self.loop is None or session.stop.is_set():
            return
        self.loop.call_later(0.06, self._flush_pending_repaint, session, gen)

    def _flush_pending_repaint(self, session: Session, gen: int) -> None:
        tail = session.repaint_filter.flush_pending(gen)
        if tail:
            self._emit_output(session, tail)

    def _read(self, session: Session) -> None:
        outcome = 'exited'
        while True:
            try:
                chunk = session.pty.read(4096)
            except PtyClosed:
                break
            except Exception:
                outcome = 'read_error'
                break
            if not chunk:
                break
            emit, pending_gen = session.repaint_filter.feed(chunk)
            if pending_gen is not None and self.loop is not None:
                self.loop.call_soon_threadsafe(self._arm_repaint_flush, session, pending_gen)
            if emit:
                self._emit_output(session, emit)
        tail = session.repaint_filter.flush_pending()
        if tail:
            self._emit_output(session, tail)
        try:
            if self.journals is not None and session.journal_id:
                self.journals.end_session(session, outcome=outcome)
            self.loop.call_soon_threadsafe(self.close_session, session.id, session)
        finally:
            session.reader_done.set()

    def subscribe_task_events(self, client: Client, after: str = "", replay: bool = True) -> list[bytes]:
        if (self.clients.get(client.key) is not client or client.failure
                or (client.authorize is not None and not client.authorize())):
            return []
        client.task_subscribed = True
        channel = client.channel if client.key.startswith("relay-") else ""
        events = self.task_events.replay(client.token, after if replay else "", channel)
        if not replay:
            return [pack_json(OP_TASK_EVENT, {"type": "cursor", "cursor": events[-1]["event_id"] if events else ""})]
        return [pack_json(OP_TASK_EVENT, event) for event in events]

    def _task_output(self, session_id: str, data: bytes) -> None:
        session = self.sessions.get(session_id)
        if session is None:
            return
        previous_app = session.task_detector.app
        completed = session.task_detector.feed(data)
        detected_cwd = extract_cwd_from_output(data)
        if detected_cwd and detected_cwd != session.last_cwd:
            session.last_cwd = detected_cwd
            self.save_terminal_memory()
        if session.task_detector.app != previous_app:
            self._catalog()
            self.save_terminal_memory()
        window = self.windows.get(session.window_id)
        group = self.groups.get(window.group_id) if window is not None else None
        if group is None:
            return
        for _ in range(completed):
            event = self.task_events.append(group.owner, {
                "session": session.id, "window": window.id, "title": window.title,
                "machine": self.machine, "project": self.project,
                "status": "completed", "summary": DEFAULT_SUMMARY,
                "agent": session.task_detector.app,
            }, group.channel)
            for client in list(self.clients.values()):
                if client.task_subscribed and self._channel_ok(client, session):
                    self._send(client, pack_json(OP_TASK_EVENT, event))

    def _feed_frame(self, client: Client, op: int, session_id: str, data: bytes) -> bytes:
        # The session id is only for a relay client that receives every window.
        # A direct pane must get raw terminal bytes, or the id is painted on the prompt.
        if client.multiplex or client.key.startswith("relay-"):
            return pack_feed(op, session_id, data)
        return pack(op, fit_payload(data, snapshot=op == OP_SNAPSHOT))

    def _feed_snapshot(self, client: Client) -> bytes:
        session = self.view(client)
        if session is None:
            return pack(OP_SNAPSHOT, b"")
        return self._session_snapshot(client, session)

    def _client_backlog(self, client: Client) -> int:
        extra = client.backpressure() if client.backpressure is not None else 0
        return client.queue.qsize() + extra

    def _clear_chunks(self, client: Client) -> None:
        client.chunk_queues.clear()
        client.chunk_tails.clear()
        client.chunk_order.clear()
        if client.chunk_handle is not None:
            client.chunk_handle.cancel()
            client.chunk_handle = None

    def _cancel_session_chunks(self, client: Client, session_id: str) -> None:
        client.chunk_tails.pop(session_id, None)
        if client.chunk_queues.pop(session_id, None) is not None:
            client.chunk_order = deque(sid for sid in client.chunk_order if sid != session_id)
            if not client.chunk_order and client.chunk_handle is not None:
                client.chunk_handle.cancel()
                client.chunk_handle = None

    def _drain_chunks(self, client: Client) -> None:
        client.chunk_handle = None
        if (client.failure or self.clients.get(client.key) is not client
                or (client.authorize is not None and not client.authorize())):
            self._clear_chunks(client)
            return
        if client.remote_paused:
            return
        bounded = client.queue.maxsize > 0 or client.backpressure is not None
        limit = min(CHUNK_INFLIGHT_LIMIT, max(1, client.queue.maxsize // 2)) if client.queue.maxsize > 0 else CHUNK_INFLIGHT_LIMIT
        while client.chunk_order and (not bounded or self._client_backlog(client) < limit):
            sid = client.chunk_order.popleft()
            queue = client.chunk_queues.get(sid)
            if not queue or (client.multiplex and self.subscribed_session(client, sid) is None):
                client.chunk_queues.pop(sid, None)
                client.chunk_tails.pop(sid, None)
                continue
            frame = queue.popleft()
            if queue:
                client.chunk_order.append(sid)
            else:
                client.chunk_queues.pop(sid, None)
            self._send(client, frame)
            if client.failure:
                self._clear_chunks(client)
                return
        if not client.remote_paused and client.chunk_order and self.loop is not None:
            client.chunk_handle = self.loop.call_later(.004, self._drain_chunks, client)

    def _send_snapshot(self, client: Client, session: Session) -> None:
        self._cancel_session_chunks(client, session.id)
        frames = self._session_snapshot_frames(client, session)
        if not frames:
            return
        if len(frames) == 1 or self.loop is None:
            for frame in frames:
                self._send(client, frame)
            return
        client.chunk_queues[session.id] = deque(frames)
        client.chunk_order.append(session.id)
        self._drain_chunks(client)

    def _session_snapshot_frames(self, client: Client, session: Session) -> list[bytes]:
        if not (client.multiplex and client.history_context and client.history_resume and client.history_chunks):
            client.chunk_tails.pop(session.id, None)
            return [self._session_snapshot(client, session)]
        session.pump.mark_grid(session.cols, session.rows)
        cursor = client.history_after.pop(session.id, None)
        if cursor is not None:
            data, position, context = session.pump.history_resume_position(cursor['position'], cursor['epoch'], cursor['stream_id'])
        else:
            data, position, context = session.pump.history_snapshot_position()
        client.feed_offsets[session.id] = position
        context.update(v=2, stream_id=session.pump.stream_id)
        start = position - len(data)
        if len(data) < HISTORY_CHUNK_BYTES:
            client.chunk_tails.pop(session.id, None)
            context.update(end_position=position)
            return [pack_history_context(session.id, context, data)]
        client.chunk_tails[session.id] = (session.pump.stream_id, context['epoch'], position)
        frames = []
        for offset in range(0, len(data), HISTORY_CHUNK_BYTES):
            chunk = data[offset:offset + HISTORY_CHUNK_BYTES]
            part = {**context, 'kind': context['kind'] if offset == 0 else 'resume',
                    'end_position': start + offset + len(chunk)}
            frames.append(pack_history_context(session.id, part, chunk))
        frames.append(pack_history_context(session.id, {**context, 'kind': 'resume', 'end_position': position}, b''))
        return frames

    def _session_snapshot(self, client: Client, session: Session) -> bytes:
        if client.multiplex and client.history_context:
            session.pump.mark_grid(session.cols, session.rows)
            cursor = client.history_after.pop(session.id, None)
            if not client.history_resume:
                cursor = None
            if cursor is not None:
                data, position, context = session.pump.history_resume_position(cursor['position'], cursor['epoch'], cursor['stream_id'])
                try:
                    frame = pack_history_context(session.id, context, data)
                except ProtocolError:
                    # An exact delta cannot be cropped to fit the envelope budget.
                    data, position, context = session.pump.history_snapshot_position()
                else:
                    client.feed_offsets[session.id] = position
                    return frame
            else:
                data, position, context = session.pump.history_snapshot_position()
            if client.history_resume:
                context.update(v=2, end_position=position, stream_id=session.pump.stream_id)
            client.feed_offsets[session.id] = position
            return pack_history_context(session.id, context, data)
        data, position = session.pump.snapshot_position()
        if client.multiplex:
            client.feed_offsets[session.id] = position
        return self._feed_frame(client, OP_SNAPSHOT, session.id, data)

    def _channel_ok(self, client: Client, session: Session) -> bool:
        window = self.windows.get(session.window_id)
        group = self.groups.get(window.group_id) if window is not None else None
        if group is None or group.owner != client.token:
            return False
        if not client.key.startswith("relay-") or not client.channel:
            return True
        return group.channel == client.channel

    def _feed_targets(self, session: Session) -> list[Client]:
        with self._lock:
            targets = []
            for client in self.clients.values():
                if client.multiplex:
                    if session.id in client.subscriptions and self._channel_ok(client, session):
                        targets.append(client)
                    continue
                # A relay client receives every open session on its channel.
                if client.key.startswith("relay-") and client.window_id:
                    if self._channel_ok(client, session):
                        targets.append(client)
                elif self._view_locked(client) is session:
                    targets.append(client)
            return targets

    def _flushed(self, session_id: str, data: bytes, overflow: bool) -> None:
        session = self.sessions.get(session_id)
        if session is None:
            return
        targets = self._feed_targets(session)
        if not targets:
            return
        op = OP_SNAPSHOT if overflow else OP_OUTPUT
        packed_cache: dict[tuple, bytes] = {}
        for client in targets:
            if session_id in client.pending_replays:
                continue
            if self._pace_client(client, session_id):
                continue
            if overflow and client.reliable:
                # The staged bytes were dropped, but the ring retained them: a
                # full snapshot is a lossless recovery, same as for unreliable
                # clients. Disconnecting a local UI here only costs the
                # resubscribe replay storm this pacing exists to prevent.
                if client.delegated:
                    self.fail_client(client, "PTY output overflow; reconnect for bounded history replay")
                    continue
            chunk = data
            end = session.pump.flushed_position
            chunk_offset = 0
            if client.multiplex and not overflow and end:
                # A new subscriber's snapshot can already contain this pending batch.
                seen = client.feed_offsets.get(session_id, 0)
                if seen >= end:
                    continue
                chunk_offset = max(0, seen - (end - len(data)))
                chunk = data[chunk_offset:]
                client.feed_offsets[session_id] = end
            if client.multiplex and client.history_context:
                try:
                    if overflow:
                        self._send_snapshot(client, session)
                        continue
                    else:
                        cache_key = (client.history_resume, chunk_offset)
                        frame = packed_cache.get(cache_key)
                        if frame is None:
                            context = session.pump.flushed_history_context()
                            if client.history_resume:
                                context.update(v=2, end_position=end, stream_id=session.pump.stream_id)
                            frame = pack_history_context(session_id, context, chunk)
                            packed_cache[cache_key] = frame
                except ProtocolError:
                    self.fail_client(client, 'History output frame overflow; reconnect for bounded replay')
                    continue
                if session_id in client.chunk_queues:
                    queue = client.chunk_queues[session_id]
                    cap = client.queue.maxsize or 256
                    if len(queue) >= cap:
                        self._cancel_session_chunks(client, session_id)
                        client.resync_pending.add(session_id)
                        if not client.remote_paused and client.resync_handle is None and self.loop is not None:
                            client.resync_handle = self.loop.call_later(.004, self._drain_resyncs, client)
                    else:
                        queue.append(frame)
                    continue
                self._send(client, frame)
            else:
                self._send(client, self._feed_frame(client, op, session_id, chunk))

    def _client_summary(self, client: Client) -> dict:
        summary = self.summary(client.token, history_context=client.history_context)
        if not client.conversation_journal or client.delegated:
            summary['capabilities'].pop('conversation_journal', None)
        if not client.managed_conversation or client.delegated:
            summary['capabilities'].pop('managed_conversation', None)
        if self.decorate_catalog is not None:
            self.decorate_catalog(client, summary)
        return summary

    def _catalog(self) -> None:
        for client in list(self.clients.values()):
            summary = self._client_summary(client)
            if client.multiplex:
                summary["controls"] = self.controls(client)
            self._send(client, pack_json(OP_SESSIONS, summary))

    def _send(self, client: Client, frame: bytes) -> None:
        if client.failure or (client.authorize is not None and not client.authorize()):
            return
        try:
            client.queue.put_nowait(frame)
        except asyncio.QueueFull:
            if client.reliable:
                self.fail_client(client, "Slow client output queue overflow; reconnect for bounded history replay")
                return
            try:
                client.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                client.queue.put_nowait(frame)
            except asyncio.QueueFull:
                self.detach(client.key)

    def fail_client(self, client: Client, reason: str) -> None:
        if client.failure:
            return
        client.failure = reason
        self.detach(client.key)
        while not client.queue.empty():
            client.queue.get_nowait()
        client.queue.put_nowait(None)
