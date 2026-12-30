"""Serve current UI assets while existing daemons keep ownership of their PTYs."""

from __future__ import annotations

import argparse
import asyncio
import codecs
from dataclasses import dataclass, field
import hashlib
import hmac
from html import escape
from inspect import signature
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from . import web
from .defaults import default_update_feed
from .security import request_allowed, tls_context, transport_options, FIRST_FRAME_S
from .desktop import health, port_open
from .frontend_endpoints import FrontendEndpointRegistry, dynamic_health, read_startup
from .hub import TAB_THEMES
from .protocol import ProtocolError, OP_HELLO, OP_GROUP, OP_SESSIONS, OP_INPUT_SESSION, OP_SUBSCRIBE, OP_PING, OP_PONG, pack, pack_json, unpack, unpack_json
from .pty import ConptyInputFilter

NATIVE_UPDATE_API = 2
UPDATE_CHECK_SECONDS = 6 * 60 * 60
UI_FILES = ("workspace.html", "workspace.js", "workspace.css", "terminal-client.js", "tab-themes.js", "tab-themes.css",
            "xterm.js", "xterm.css", "xterm-fit.js", "xterm-unicode11.js", "xterm-webgl.js", "xterm-links.js",
            "agent-modes/codex.json", "agent-modes/claude-code.json", "agent-modes/grok.json",
            "agent-modes/kimi.json", "agent-modes/pi-dev.json", "agent-modes/cursor-cli.json")
STATIC_ROOT = Path(__file__).parent / "static"
WORKSPACE_CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self' https: ws: wss:; img-src 'self' data:; base-uri 'none'; frame-src 'none'; frame-ancestors 'none'; object-src 'none'"
_LOCAL_WORKSPACES = "/__local-workspaces"
_LOCAL_WORKSPACE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,31}')
_LOCAL_WORKSPACE_FIELDS = {'id', 'name', 'port', 'owner_token_file'}
_LOCAL_WORKSPACES_LIMIT = 8
_NO_LOCAL_PROXY = {'proxy': None} if 'proxy' in signature(connect).parameters else {}
_TOKEN_STATE_FIELDS = {'token', 'owner_token', 'default_token', 'default_relay_token',
                       'default_relay_token_source', 'default_relay_token_error'}


@dataclass(frozen=True)
class _LocalWorkspace:
    id: str
    name: str
    port: int
    token_file: Path = field(repr=False)

    @property
    def backend(self):
        return f'ws://127.0.0.1:{self.port}/ws'

    @property
    def path(self):
        return f'{_LOCAL_WORKSPACES}/{self.id}/ws'

    def public(self):
        return {'id': self.id, 'name': self.name, 'backend': self.backend, 'path': self.path}


class _LocalWorkspaceSocket(connect):
    def process_redirect(self, exc):
        return exc


def _local_workspace_file(path):
    from .conversation_sources import check_private_file
    candidate = Path(path).absolute()
    if candidate.drive.startswith('\\') or ':' in candidate.name:
        raise ValueError('Invalid local workspace file')
    return check_private_file(candidate).resolve(strict=True)


def _load_local_workspaces(manifest, primary, primary_token):
    if manifest is None:
        return None, {}
    from .conversation_contract import _unique
    try:
        manifest = _local_workspace_file(manifest)
        with manifest.open('rb') as source:
            raw = source.read(16385)
        if len(raw) > 16384:
            raise ValueError()
        entries = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
        if not isinstance(entries, list) or len(entries) > _LOCAL_WORKSPACES_LIMIT:
            raise ValueError()
        ids, ports, credentials = set(), {urlsplit(primary).port or 80}, {Path(primary_token).resolve()}
        routes = {}
        for entry in entries:
            if not isinstance(entry, dict) or entry.keys() != _LOCAL_WORKSPACE_FIELDS:
                raise ValueError()
            source_id, name, port = (entry[key] for key in ('id', 'name', 'port'))
            token_file = entry['owner_token_file']
            if (not isinstance(source_id, str) or not _LOCAL_WORKSPACE_ID.fullmatch(source_id)
                    or source_id in ids
                    or not isinstance(name, str) or not 0 < len(name.strip()) <= 64
                    or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in name)
                    or len(name.encode('utf-8')) > 256
                    or type(port) is not int or not 1 <= port <= 65535 or port in ports
                    or not isinstance(token_file, str) or not token_file or len(token_file) > 4096
                    or any(ord(char) < 32 or ord(char) == 127 for char in token_file)):
                raise ValueError()
            credential = _local_workspace_file(manifest.parent / token_file)
            if credential in credentials or credential == manifest:
                raise ValueError()
            route = _LocalWorkspace(source_id, name.strip(), port, credential)
            ids.add(source_id)
            ports.add(port)
            credentials.add(credential)
            routes[route.path] = route
        identity = json.dumps([str(manifest), [[route.id, route.name, route.port, str(route.token_file)]
                                               for route in routes.values()]], separators=(',', ':'))
        return hashlib.sha256(identity.encode()).hexdigest()[:16], routes
    except (OSError, TypeError, ValueError, UnicodeError, RecursionError):
        raise ValueError('Local workspace configuration is invalid or unavailable') from None


def numeric_version(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', value):
        return tuple(int(part) for part in value.split('.'))
    return None


def native_bundle_version():
    if not getattr(sys, 'frozen', False):
        return None
    try:
        with (Path(sys.executable).resolve().parent.parent / 'version.txt').open(encoding='utf-8-sig') as source:
            value = source.read(65).strip()
        return value if len(value) <= 64 and numeric_version(value) is not None else None
    except (OSError, UnicodeError, ValueError):
        return None


def bundled_ui_files() -> dict[str, bytes]:
    from .workspace import PAGE, javascript
    return {name: PAGE.encode("utf-8") if name == "workspace.html" else javascript(STATIC_ROOT).encode('utf-8') if name == 'workspace.js' else (STATIC_ROOT / name).read_bytes() for name in UI_FILES}


def bundled_ui_fingerprint(files: dict[str, bytes]) -> str:
    digest=hashlib.sha256()
    for name in sorted(files):
        content=files[name]
        digest.update(name.encode('utf-8')+b'\0'+len(content).to_bytes(8,'big')+content)
    return digest.hexdigest()


def inherited_update_floors(base: Path) -> list[dict]:
    from .ui_updates import MAX_MANIFEST, UpdateError
    paths=[base/'state.json',*sorted((base/'native').glob('*/state.json'))]
    result=[]
    for path in paths:
        if not path.is_file():
            continue
        raw=path.read_bytes()
        if len(raw)>MAX_MANIFEST:
            raise UpdateError('Oversized inherited update state')
        try:
            result.append(json.loads(raw))
        except (ValueError,UnicodeError) as exc:
            raise UpdateError('Invalid inherited update state') from exc
    return result


def revision() -> str:
    from .workspace import PAGE
    digest = hashlib.sha256(("frontend-v2-updates" + web.PAGE + PAGE).encode())
    for name, _content_type in web.STATIC.values():
        digest.update(web.static_text(name).encode())
    for path in [Path(__file__), STATIC_ROOT / "native-updates.js", STATIC_ROOT / "update-trust.json", Path(__file__).with_name("ui_updates.py"), Path(__file__).with_name("token_config.py")]:
        if path.exists():
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


class Frontend:
    def __init__(self, backend: str, theme_file: Path | None = None, *, update_root: Path | None = None,
                 update_feed: str | None = None, update_trust: dict | None = None,
                 default_token_file: Path | None = None, owner_token_file: Path | None = None,
                 local_workspaces_file: Path | None = None):
        parsed = urlsplit(backend)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in {"", "/"}:
            raise ValueError("The local frontend requires a loopback HTTP daemon URL")
        self.backend = backend.rstrip("/")
        self.dynamic_endpoint = None
        self.version = revision()
        self.bundled_version = native_bundle_version()
        key = hashlib.sha256(self.backend.encode()).hexdigest()[:12]
        self.theme_file = theme_file or Path.home() / ".supermonoagent" / f"frontend-themes-{key}.json"
        self.default_token_file = default_token_file
        self.token_config_state = self.theme_file.parent
        self.owner_token_file = (Path(owner_token_file) if owner_token_file is not None
                                 else self.token_config_state / "token").resolve()
        self.local_workspaces_id, self.local_workspaces = _load_local_workspaces(
            local_workspaces_file, self.backend, self.owner_token_file)
        from .console_snapshot import FooterRecovery
        self.footer_recovery = FooterRecovery(self.theme_file.parent, self.backend)
        try:
            saved = json.loads(self.theme_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.themes = {key: value for key, value in saved.items() if isinstance(value, str) and value in TAB_THEMES} if isinstance(saved, dict) else {}
        self.views: dict = {}
        from .ui_updates import UpdateStore
        bundled_files = bundled_ui_files()
        self.bundle_fingerprint = bundled_ui_fingerprint(bundled_files)
        native_namespace = update_root is None and theme_file is None
        update_base = Path.home() / ".supermonoagent" / "ui-updates" / "desktop"
        self.update_root = Path(update_root) if update_root is not None else (theme_file.parent / "ui-updates" if theme_file is not None else update_base / "native" / self.bundle_fingerprint)
        self.update_feed = update_feed if update_feed is not None else default_update_feed()
        self.update_store = UpdateStore(self.update_root, "desktop", bundled_files, update_trust, native_api=NATIVE_UPDATE_API)
        if native_namespace:
            self.update_store.inherit_floor(inherited_update_floors(update_base), bundle_fingerprint=self.bundle_fingerprint)
        self.update_store.recover_pending()
        self.update_nonce = secrets.token_urlsafe(32)
        self.update_bridge = (STATIC_ROOT / "native-updates.js").read_bytes()
        self.update_candidate = None
        self.update_envelope = None
        self.update_prepared = None
        self.update_phase = "current"
        self.update_message = "界面已是当前版本。"
        self.update_last_check = 0.0
        self.update_lock = asyncio.Lock()
        self.update_clients = set()
        self.update_windows = {}
        self.update_watchdog = None
        self.update_wake = asyncio.Event()

    @staticmethod
    def _response(connection, status, body, content_type, *, immutable=False):
        response = connection.respond(status, "")
        response.body = body if isinstance(body, bytes) else body.encode("utf-8")
        for header in ("Content-Length", "Content-Type", "Cache-Control"):
            if header in response.headers:
                del response.headers[header]
        response.headers["Content-Length"] = str(len(response.body))
        response.headers["Content-Type"] = content_type
        response.headers["Cache-Control"] = "public,max-age=31536000,immutable" if immutable else "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @staticmethod
    def _native_origin_allowed(connection, request):
        try:
            if not request_allowed(connection, request):
                return False
            authority = request.headers.get("Host", "")
            parsed = urlsplit("http://" + authority)
            if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
                return False
            scheme = "https" if connection.transport.get_extra_info("ssl_object") else "http"
            return request.headers.get("Origin") == scheme + "://" + authority
        except (ValueError, AttributeError, LookupError):
            return False

    @staticmethod
    def _workspace_origin_allowed(connection, request, *, websocket=False):
        """Secondary owner credentials require the exact IPv4 loopback origin."""
        try:
            peer, local = connection.remote_address, connection.local_address
            if not peer or not local or peer[0] != '127.0.0.1' or local[0] != '127.0.0.1':
                return False
            scheme = 'https' if connection.transport.get_extra_info('ssl_object') else 'http'
            authority = '127.0.0.1' if local[1] == (443 if scheme == 'https' else 80) else f'127.0.0.1:{local[1]}'
            if request.headers.get('Host') != authority:
                return False
            origin = request.headers.get('Origin')
            if origin is not None or websocket:
                return origin == f'{scheme}://{authority}'
            # Same-origin GET may omit Origin. Chromium's Fetch Metadata
            # header is browser-controlled and identifies the caller's page.
            return request.headers.get('Sec-Fetch-Site') == 'same-origin'
        except (ValueError, AttributeError, TypeError, LookupError):
            return False

    def update_status(self):
        status = self.update_store.status()
        candidate = self.update_candidate
        return {**status, "native_api": NATIVE_UPDATE_API, "phase": self.update_phase, "message": self.update_message,
                "available": {"revision": candidate["revision"], "sequence": candidate["sequence"]} if candidate else None}

    def _start_update_watchdog(self):
        self.update_wake.set()
        if self.update_watchdog is None or self.update_watchdog.done():
            self.update_watchdog = asyncio.create_task(self._watch_update_boot())

    async def _watch_update_boot(self):
        while True:
            before = await asyncio.to_thread(self.update_store.status)
            if not before.get("pending"):
                self.update_wake.clear()
                try:
                    await asyncio.wait_for(self.update_wake.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass
                continue
            await asyncio.sleep(.25)
            before = await asyncio.to_thread(self.update_store.status)
            if not before.get("pending"):
                continue
            boot = await asyncio.to_thread(self.update_store.begin_boot)
            if boot and time.time() >= boot["deadline"]:
                await asyncio.to_thread(self.update_store.fail, boot["ticket"], "UI startup readiness deadline exceeded")
            after = await asyncio.to_thread(self.update_store.status)
            if before["active_revision"] != after["active_revision"]:
                self.update_phase = "rolled-back"
                self.update_message = "新界面未能启动，已恢复上一版本。"
                await self._update_broadcast({"event": "rollback", "failed_revision": before["active_revision"], **self.update_status()})

    async def close_updates(self):
        if self.update_watchdog is not None:
            self.update_watchdog.cancel()
            await asyncio.gather(self.update_watchdog, return_exceptions=True)

    async def _update_broadcast(self, message):
        if self.update_clients:
            await asyncio.gather(*(client.send(json.dumps(message, ensure_ascii=False)) for client in tuple(self.update_clients)), return_exceptions=True)

    def _workspace_document(self, revision=None, window_id=None):
        from .ui_updates import UpdateError
        requested_revision = revision
        status = self.update_store.status()
        revision = revision or status["active_revision"]
        try:
            snapshot = self.update_store.snapshot(revision)
        except (OSError, UpdateError):
            if requested_revision is not None:
                raise
            self.update_store.recover_pending()
            status = self.update_store.status()
            revision = status["active_revision"]
            snapshot = self.update_store.snapshot(revision)
        boot = self.update_store.begin_boot() if revision == status["active_revision"] else None
        if requested_revision is None and self.update_store.status()["active_revision"] != revision:
            return self._workspace_document(window_id=window_id)
        if boot and boot["revision"] != revision:
            boot = None
        try:
            html = snapshot["workspace.html"].decode("utf-8")
        except UnicodeDecodeError:
            if not boot:
                raise
            self.update_store.fail(boot["ticket"], "Invalid UTF-8 workspace HTML")
            return self._workspace_document(window_id=window_id)
        assets = "|".join(re.escape(name) for name in UI_FILES if name != "workspace.html")
        html = re.sub(r'((?:src|href)\s*=\s*["\'])/?(?:__ui/[A-Za-z0-9._-]+/)?(' + assets + r')((?:[?#][^"\']*)?)(["\'])',
                      lambda match: match[1] + "/__ui/" + revision + "/" + match[2] + self._bundled_asset_query(revision, match[3]) + match[4], html)
        sequence = status.get("active_sequence", 0) if revision == status["active_revision"] else status.get("previous_sequence", 0) if revision == status.get("previous_revision") else 0
        values = {"nonce": self.update_nonce, "revision": revision, "sequence": sequence,
                  "ticket": boot["ticket"] if boot else "", "generation": boot.get("generation", 0) if boot else 0}
        if window_id and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", window_id):
            if window_id not in self.update_windows and len(self.update_windows) >= 128:
                self.update_windows.pop(next(iter(self.update_windows)))
            self.update_windows[window_id] = {"revision": revision, "sequence": values["sequence"], "generation": values["generation"]}
        attributes = " ".join('data-' + name + '="' + escape(str(value), quote=True) + '"' for name, value in values.items())
        bridge = '<script src="/__updates/native-updates.js" ' + attributes + '></script>'
        html = re.sub(r'^\s*<!doctype[^>]*>', '', html, count=1, flags=re.IGNORECASE)
        return "<!doctype html>" + bridge + html

    def _bundled_asset_query(self, revision, suffix):
        if revision != 'bundled':
            return suffix
        path, marker, fragment = suffix.partition('#')
        return path + ('&' if '?' in path else '?') + 'bundle=' + self.bundle_fingerprint + (marker + fragment if marker else '')

    async def _check_update(self, automatic=False):
        from . import ui_updates
        async with self.update_lock:
            if automatic and self.update_last_check and time.monotonic() - self.update_last_check < UPDATE_CHECK_SECONDS:
                return self.update_status()
            self.update_last_check = time.monotonic()
            self.update_phase = "checking"
            self.update_message = "正在检查界面更新…"
            try:
                raw = await asyncio.to_thread(ui_updates.fetch_manifest, self.update_feed)
                candidate = await asyncio.to_thread(ui_updates.verify_envelope, raw, self.update_store.trust, "desktop", native_api=NATIVE_UPDATE_API)
                status = self.update_store.status()
                if candidate["sequence"] in status.get("failed_sequences", []):
                    self.update_candidate = self.update_envelope = None
                    self.update_phase, self.update_message = "current", "失败的界面版本已隔离，等待后续更新。"
                else:
                    bundled_number, candidate_number = numeric_version(self.bundled_version), numeric_version(candidate['revision'])
                    included = candidate_number <= bundled_number if bundled_number is not None and candidate_number is not None else candidate['sequence'] <= status.get('native_bundle_floor', 0)
                    native_current = status.get("active_revision") == "bundled" and included
                    if not native_current or candidate["sequence"] >= status.get("highest_sequence", 0):
                        candidate = await asyncio.to_thread(self.update_store.observe, raw)
                    if native_current or candidate["sequence"] <= status.get("active_sequence", 0):
                        self.update_candidate = self.update_envelope = None
                        self.update_phase, self.update_message = "current", "界面已是当前版本。"
                    else:
                        self.update_candidate, self.update_envelope = candidate, raw
                        self.update_phase, self.update_message = "available", "发现界面更新 " + candidate["revision"] + "；可在方便时下载并更新。"
            except ui_updates.UpdateIncompatible:
                self.update_candidate = self.update_envelope = None
                self.update_phase, self.update_message = "incompatible", "此更新需要新版原生外壳，请先更新 Windows 安装包。"
            except Exception as error:
                self.update_candidate = self.update_envelope = None
                self.update_phase, self.update_message = "offline", "检查更新失败：" + str(error)[:240]
            return self.update_status()

    async def _update_operation(self, message):
        from . import ui_updates
        op = message.get("op")
        if op == "status":
            return self.update_status()
        if op == "check":
            return await self._check_update(message.get("automatic") is True)
        if op == "download":
            async with self.update_lock:
                if not self.update_envelope or not self.update_candidate:
                    raise ValueError("No verified update is available")
                raw, candidate = self.update_envelope, self.update_candidate
                archive = await asyncio.to_thread(ui_updates.fetch_archive, candidate, self.update_feed, "desktop")
                payload = await asyncio.to_thread(ui_updates.verify_envelope, raw, self.update_store.trust, "desktop", native_api=NATIVE_UPDATE_API)
                await asyncio.to_thread(ui_updates.verify_archive, payload, archive, "desktop")
                identifier = secrets.token_urlsafe(24)
                self.update_prepared = {"id": identifier, "envelope": raw, "archive": archive, "revision": candidate["revision"]}
                self.update_phase, self.update_message = "prepared", "更新已验证，等待输入法完成后应用。"
                return {**self.update_status(), "prepared": identifier}
        if op == "activate":
            async with self.update_lock:
                prepared = self.update_prepared
                if not prepared or not hmac.compare_digest(str(message.get("prepared") or ""), prepared["id"]):
                    raise ValueError("Prepared update is no longer available")
                self.update_prepared = None
                await asyncio.to_thread(self.update_store.install, prepared["envelope"], prepared["archive"])
                await asyncio.to_thread(self.update_store.begin_boot)
                self._start_update_watchdog()
                self.update_candidate = self.update_envelope = None
                self.update_phase, self.update_message = "installed", "更新已安装，正在重新加载界面。"
                return {**self.update_status(), "reload": True}
        if op in {"ready", "fail"}:
            boot = await asyncio.to_thread(self.update_store.begin_boot)
            if not boot or boot["ticket"] != message.get("ticket") or boot["revision"] != message.get("revision") or boot.get("generation", 0) != message.get("generation") or time.time() >= boot["deadline"]:
                raise ValueError("Stale UI startup ticket")
            if op == "ready":
                await asyncio.to_thread(self.update_store.acknowledge, boot["ticket"])
                self.update_phase, self.update_message = "current", "界面启动已确认。"
            else:
                await asyncio.to_thread(self.update_store.fail, boot["ticket"], "UI startup failed")
                self.update_phase, self.update_message = "rolled-back", "新界面启动失败，已恢复上一版本。"
                await self._update_broadcast({"event": "rollback", "failed_revision": boot["revision"], **self.update_status()})
            return self.update_status()
        if op == "rollback":
            await asyncio.to_thread(self.update_store.rollback)
            self.update_phase, self.update_message = "rolled-back", "已恢复上一界面版本。"
            return {**self.update_status(), "reload": True}
        raise ValueError("Unknown update operation")

    async def update_handler(self, client):
        self._start_update_watchdog()
        if not self._native_origin_allowed(client, client.request):
            await client.close(code=4001)
            return
        authenticated = False
        try:
            while True:
                raw = await (client.recv() if authenticated else asyncio.wait_for(client.recv(), FIRST_FRAME_S))
                if not isinstance(raw, str) or len(raw) > 16384:
                    await client.close(code=4001)
                    return
                message = json.loads(raw)
                if not isinstance(message, dict) or not hmac.compare_digest(str(message.get("nonce") or ""), self.update_nonce):
                    await client.close(code=4001)
                    return
                authenticated = True
                self.update_clients.add(client)
                try:
                    result = await self._update_operation(message)
                    await client.send(json.dumps({"id": message.get("id"), "ok": True, **result}, ensure_ascii=False))
                except Exception as error:
                    await client.send(json.dumps({"id": message.get("id"), "ok": False, "error": str(error)[:240], **self.update_status()}, ensure_ascii=False))
        except (ConnectionClosed, asyncio.TimeoutError, ValueError, TypeError):
            pass
        finally:
            self.update_clients.discard(client)

    async def serve_http(self, connection, request):
        if not request_allowed(connection, request, getattr(self, 'allowed_origins', ())):
            return web.text_response(connection, 403, 'Forbidden', 'text/plain')
        path = request.path.split("?", 1)[0]
        if path == _LOCAL_WORKSPACES or path.startswith(_LOCAL_WORKSPACES + '/'):
            catalog = path == _LOCAL_WORKSPACES
            if path != request.path or not self._workspace_origin_allowed(connection, request, websocket=not catalog):
                return self._response(connection, 403, 'Forbidden', 'text/plain')
            if catalog:
                body = json.dumps({'primary_backend': self.backend,
                                   'workspaces': [route.public() for route in self.local_workspaces.values()]})
                return self._response(connection, 200, body, 'application/json; charset=utf-8')
            if path in self.local_workspaces:
                return None
            return self._response(connection, 404, 'Unknown local workspace', 'text/plain')
        if path == "/__updates/health":
            state = self.update_store.status()
            window_id = parse_qs(urlsplit(request.path).query).get("window", [""])[0]
            document = self.update_windows.get(window_id, {})
            return self._response(connection, 200, json.dumps({"ok": True, "role": "frontend-ui", "active_revision": state["active_revision"],
                "generation": state.get("generation", 0), "recovery_generation": len(state.get("failed_sequences", [])),
                "failed_sequences": state.get("failed_sequences", []), "document_revision": document.get("revision"), "document_sequence": document.get("sequence")}), "application/json")
        if path == "/__updates/ws":
            if "?" in request.path or not self._native_origin_allowed(connection, request):
                return self._response(connection, 403, "Forbidden", "text/plain")
            return None
        if path == "/__updates/native-updates.js":
            return self._response(connection, 200, self.update_bridge, "text/javascript; charset=utf-8")
        if path in {"/workspace", "/workspace/"}:
            self._start_update_watchdog()
            window_id = parse_qs(urlsplit(request.path).query).get("native_window", [None])[0]
            response = self._response(connection, 200, self._workspace_document(window_id=window_id), "text/html; charset=utf-8")
            response.headers["Content-Security-Policy"] = WORKSPACE_CSP
            return response
        if path.startswith("/__ui/"):
            parts = path.split("/", 3)
            if len(parts) != 4 or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", parts[2]) or parts[3] not in UI_FILES:
                return self._response(connection, 404, "Unknown UI asset", "text/plain")
            try:
                if parts[3] == "workspace.html":
                    body = self._workspace_document(parts[2])
                else:
                    body = self.update_store.snapshot(parts[2])[parts[3]]
            except (KeyError, ValueError, OSError):
                return self._response(connection, 404, "Unknown UI revision", "text/plain")
            content_type = "application/json; charset=utf-8" if parts[3].endswith(".json") else "text/javascript; charset=utf-8" if parts[3].endswith(".js") else "text/css; charset=utf-8" if parts[3].endswith(".css") else "text/html; charset=utf-8"
            response = self._response(connection, 200, body, content_type, immutable=parts[3] != "workspace.html" and parts[2] != "bundled")
            if parts[3] == "workspace.html":
                response.headers["Content-Security-Policy"] = WORKSPACE_CSP
            return response
        if path == "/health":
            try:
                status = await asyncio.to_thread(health, self.backend)
            except (OSError, ValueError):
                return web.text_response(connection, 503, '{"ok":false}', "application/json")
            from . import __version__
            status = {"ok": bool(status.get("ok")), "role": "frontend", "backend": self.backend, "revision": self.version,
                      "app_version": self.bundled_version or __version__,
                      "update_feed": self.update_feed, "update_root_id": _path_id(self.update_root),
                      "owner_token_file_id": _path_id(self.owner_token_file),
                      "local_workspaces_id": self.local_workspaces_id}
            if self.dynamic_endpoint is not None:
                status.update(self.dynamic_endpoint)
            return web.text_response(connection, 200, json.dumps(status), "application/json")
        content = web.page_content(path)
        if content:
            text, content_type = content
            return web.text_response(connection, 200, text, content_type)
        if path != "/ws":
            return web.text_response(connection, 404, "not found", "text/plain")
        return None

    def themed_state(self, state):
        # New daemons publish themes themselves; old daemons use a local UI overlay.
        if state.get("capabilities", {}).get("window_themes"):
            return state
        return {**state, "windows": [{**window, "tab_theme": self.themes.get(window["id"], window.get("tab_theme", ""))}
                                     for window in state.get("windows", [])]}

    def default_token_state(self, state, authenticated_token, *, owner_authenticated=None):
        """Only the authenticated local owner may read this separate secret."""
        from .token_config import TokenConfigurationError, read_default_token
        service = state.get("service") if isinstance(state.get("service"), dict) else {}
        if "owner_authenticated" in service:
            owner_authenticated = service["owner_authenticated"] is True
        elif owner_authenticated is None:
            try:
                owner = read_default_token(self.owner_token_file)
            except TokenConfigurationError:
                return state
            owner_authenticated = bool(owner) and hmac.compare_digest(authenticated_token.encode("utf-8"), owner.encode("utf-8"))
        if owner_authenticated is not True:
            return state
        try:
            token = read_default_token(self.default_token_file, state_dir=self.token_config_state)
        except TokenConfigurationError as exc:
            return {**state, "service": {**service, "default_relay_token": "", "default_relay_token_error": str(exc),
                                         "default_relay_token_source": "token.txt"}}
        return {**state, "service": {**service, "default_relay_token": token,
                                     "default_relay_token_source": "token.txt"}}

    def _legacy_owner_authenticated(self, authenticated_token):
        """Probe only the configured loopback backend, without redirects/proxies."""
        from .token_config import TokenConfigurationError, read_default_token
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, request, response, code, message, headers, new_url):
                return None
        try:
            opener = build_opener(ProxyHandler({}), NoRedirect())
            with opener.open(self.backend + "/health", timeout=2) as response:
                raw = response.read(16385)
            if len(raw) > 16384:
                raise ValueError("Oversized loopback health response")
            status = json.loads(raw)
            if not isinstance(status, dict) or status.get("ok") is not True:
                raise ValueError("Unhealthy loopback backend")
            if "default_token" in status:
                owner = status["default_token"]
                # A present owner field is authoritative, including malformed/empty denial.
                return (isinstance(owner, str) and 0 < len(owner) <= 4096
                        and hmac.compare_digest(authenticated_token.encode("utf-8"), owner.encode("utf-8")))
        except (OSError, ValueError, UnicodeError):
            pass
        try:
            owner = read_default_token(self.owner_token_file)
        except TokenConfigurationError:
            return False
        return bool(owner) and hmac.compare_digest(authenticated_token.encode("utf-8"), owner.encode("utf-8"))

    async def handler(self, client):
        if client.request.path == "/__updates/ws":
            await self.update_handler(client)
            return
        if client.request.path == _LOCAL_WORKSPACES or client.request.path.startswith(_LOCAL_WORKSPACES + '/'):
            route = self.local_workspaces.get(client.request.path)
            if route is None or not self._workspace_origin_allowed(client, client.request, websocket=True):
                await client.close(code=4001, reason='Local workspace origin required')
                return
            await self._secondary_handler(client, route)
            return
        parsed = urlsplit(self.backend)
        url = urlunsplit(('ws', parsed.netloc, '/ws', '', ''))
        try:
            if urlsplit(client.request.path).query:
                raise ValueError('WebSocket query credentials are forbidden')
            first = await asyncio.wait_for(client.recv(), FIRST_FRAME_S)
            if isinstance(first, str) and len(first) <= 1024 * 1024:
                account = json.loads(first)
                if not isinstance(account, dict) or account.get('op') not in {'register', 'login', 'rotate'}:
                    raise ValueError('Invalid local account operation')
                async with connect(url, max_size=1024 * 1024, compression=None, **_NO_LOCAL_PROXY) as upstream:
                    await upstream.send(first)
                    await client.send(await asyncio.wait_for(upstream.recv(), FIRST_FRAME_S))
                await client.close()
                return
            if not isinstance(first, bytes) or len(first) > 1024 * 1024:
                raise ValueError('Binary HELLO required')
            op, payload = unpack(first)
            body = unpack_json(payload)
            token = body.get('token', '')
            if op != OP_HELLO or not isinstance(token, str) or len(token) > 4096:
                raise ValueError('Authenticated HELLO required')
            if not token:
                if not self._local_owner_connection(client):
                    raise ValueError('Authenticated HELLO required')
                # Keep existing daemons and their PTYs running. The private owner
                # credential stays inside this loopback facade, never in the UI.
                from .token_config import read_default_token
                token = read_default_token(self.owner_token_file)
                first = pack_json(OP_HELLO, {**body, 'token': token})
            headers = {'Authorization': 'Bearer ' + token} if token else {}
            async with connect(url, additional_headers=headers, max_size=1024 * 1024, compression=None,
                               **_NO_LOCAL_PROXY) as upstream:
                await upstream.send(first)
                self.views[client] = None
                input_filters = {}
                input_timers = {}
                subscribed = set()
                replay_barrier = None

                async def subscribe_in_order(message, body):
                    nonlocal subscribed, replay_barrier
                    sessions = body.get('sessions')
                    if (not isinstance(sessions, list) or len(sessions) > 256
                            or any(not isinstance(sid, str) for sid in sessions)):
                        await upstream.send(message)
                        return
                    selected = set(sessions)
                    added = list(dict.fromkeys(sid for sid in sessions if sid not in subscribed))
                    modern_chunks = ((self.views.get(client) or {}).get('capabilities') or {}).get('history_chunks') == 1
                    if body.get('refresh') is True or body.get('refresh_sessions') is not None or not added or modern_chunks:
                        await upstream.send(message)
                        subscribed = selected
                        return
                    # Legacy daemons enqueue an entire replay synchronously.
                    # Grow the replace-style subscription cumulatively, draining
                    # each replay before requesting the next. Retained sessions
                    # stay subscribed and keep their resize leases throughout.
                    retained = subscribed & selected
                    cumulative = [sid for sid in dict.fromkeys(sessions) if sid in retained]
                    for sid in added:
                        cumulative.append(sid)
                        marker = ('frontend-replay:' + secrets.token_urlsafe(24)).encode('ascii')
                        drained = asyncio.get_running_loop().create_future()
                        replay_barrier = marker, drained
                        await upstream.send(pack_json(OP_SUBSCRIBE, {**body, 'sessions': list(cumulative)}))
                        await upstream.send(pack(OP_PING, marker))
                        await drained
                        subscribed = set(cumulative)

                async def forward_input(session, data, flush=False):
                    parser, decoder = input_filters.setdefault(session, (ConptyInputFilter(), codecs.getincrementaldecoder("utf-8")(errors="replace")))
                    previous = input_timers.pop(session, None)
                    if previous is not None and previous is not asyncio.current_task():
                        previous.cancel()
                    text = decoder.decode(parser.flush_escape() if flush else parser.feed(data))
                    if text:
                        await upstream.send(pack(OP_INPUT_SESSION, session + b"\0" + text.encode("utf-8")))
                    if parser._pending and parser._paste is None:
                        async def flush_later():
                            await asyncio.sleep(0.05)
                            await forward_input(session, b"", flush=True)
                        input_timers[session] = asyncio.create_task(flush_later())

                async def receive():
                    recovery_waiting = set()
                    owner_checked = False
                    owner_authenticated = False
                    async for message in upstream:
                        op = None
                        if isinstance(message, bytes):
                            op, payload = unpack(message)
                            if op == OP_PONG and replay_barrier is not None and payload == replay_barrier[0]:
                                if not replay_barrier[1].done():
                                    replay_barrier[1].set_result(None)
                                continue
                            if op in {2, 7}:
                                state = unpack_json(payload)
                                service = state.get("service") if isinstance(state.get("service"), dict) else {}
                                if "owner_authenticated" in service:
                                    owner_checked = True
                                    owner_authenticated = service["owner_authenticated"] is True
                                elif op == 2 and not owner_checked:
                                    # Catalog-only updates cannot establish a legacy owner.
                                    owner_authenticated = await asyncio.to_thread(self._legacy_owner_authenticated, token)
                                    owner_checked = True
                                self.views[client] = state
                                message = pack_json(op, self.default_token_state(self.themed_state(state), token, owner_authenticated=owner_authenticated))
                            elif op == 8:
                                sid, separator, _raw = payload.partition(b'\0')
                                if separator and len(recovery_waiting) < 64:
                                    recovery_waiting.add(sid)
                        await client.send(message)
                        if op in {2, 7, 8}:
                            current = self.views.get(client) or {}
                            for sid in tuple(recovery_waiting):
                                if sid.decode('utf-8', 'replace') not in current.get('controls', {}):
                                    continue
                                recovery_waiting.discard(sid)
                                supplement = await asyncio.to_thread(self.footer_recovery.supplement, pack(8, sid+b'\0'), current)
                                if supplement is not None:
                                    await client.send(supplement)

                async def transmit():
                    async for message in client:
                        state = self.views.get(client)
                        if isinstance(message, bytes) and state:
                            op, payload = unpack(message)
                            if op == OP_SUBSCRIBE:
                                await subscribe_in_order(message, unpack_json(payload))
                                continue
                        if isinstance(message, bytes) and state and sys.platform == "win32" and not state.get("capabilities", {}).get("conpty_paste"):
                            op, payload = unpack(message)
                            if op == OP_INPUT_SESSION:
                                session, separator, data = payload.partition(b"\0")
                                visible = {item["id"].encode() for window in state.get("windows", []) for item in window.get("sessions", [])}
                                if separator and session in visible:
                                    await forward_input(session, data)
                                continue
                        if isinstance(message, bytes) and state and not state.get("capabilities", {}).get("window_themes"):
                            op, payload = unpack(message)
                            if op == OP_GROUP:
                                body = unpack_json(payload)
                                if body.get("action") == "tab-theme":
                                    window_id, theme = body.get("window"), body.get("theme")
                                    visible = {window["id"] for window in state.get("windows", [])}
                                    if window_id in visible and isinstance(theme, str) and (not theme or theme in TAB_THEMES):
                                        if theme:
                                            self.themes[window_id] = theme
                                        else:
                                            self.themes.pop(window_id, None)
                                        self.theme_file.parent.mkdir(parents=True, exist_ok=True)
                                        temporary = self.theme_file.with_suffix(".tmp")
                                        temporary.write_text(json.dumps(self.themes), encoding="utf-8")
                                        temporary.replace(self.theme_file)
                                        for view, summary in list(self.views.items()):
                                            if summary is not None:
                                                try:
                                                    await view.send(pack_json(OP_SESSIONS, self.themed_state(summary)))
                                                except Exception:
                                                    pass  # A closing viewer must not disconnect the others.
                                    continue
                        await upstream.send(message)

                tasks = [asyncio.create_task(receive()), asyncio.create_task(transmit())]
                try:
                    done, _pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for timer in input_timers.values():
                        timer.cancel()
                    await asyncio.gather(*input_timers.values(), return_exceptions=True)
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.TimeoutError:
            await client.close(code=1013, reason='Initial HELLO timed out; reconnect to retry')
        except (ValueError, ProtocolError):
            await client.close(code=4001, reason='Authenticated first HELLO required')
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd else 1011
            await client.close(code=code if code in {1000, 1001, 4001, 1013} else 1011,
                               reason='Local daemon connection ended; reconnect to resume')
        except Exception:
            await client.close(code=1011, reason="Local daemon connection ended; reconnect to resume")
        finally:
            self.views.pop(client, None)

    async def _secondary_handler(self, client, route):
        """Bridge a pinned secondary loopback daemon, without primary state or account handling."""
        from .token_config import read_default_token

        def hello(frame, token):
            if not isinstance(frame, bytes) or len(frame) > 1024 * 1024:
                raise ProtocolError('Binary workspace HELLO required')
            opcode, payload = unpack(frame)
            body = unpack_json(payload)
            if (opcode != OP_HELLO or body.get('token', '') != ''
                    or {'session', 'account', 'password'}.intersection(body)):
                raise ProtocolError('Uncredentialed workspace HELLO required')
            return pack_json(OP_HELLO, {**body, 'token': token})

        try:
            first = await asyncio.wait_for(client.recv(), FIRST_FRAME_S)
            # Deny browser-supplied credentials before touching the private file
            # or opening the upstream route.
            hello(first, '')
            token = await asyncio.to_thread(lambda: read_default_token(_local_workspace_file(route.token_file)))
            if not token:
                raise ValueError('Local workspace credential unavailable')
            encoded_token = (token.encode('utf-8'), json.dumps(token)[1:-1].encode())
            async with _LocalWorkspaceSocket(route.backend, max_size=1024 * 1024, compression=None,
                                             **_NO_LOCAL_PROXY) as upstream:
                await upstream.send(hello(first, token))

                async def receive():
                    async for message in upstream:
                        if not isinstance(message, bytes):
                            raise ProtocolError('Binary workspace protocol required')
                        opcode, payload = unpack(message)
                        if opcode in {2, OP_SESSIONS}:
                            state = unpack_json(payload)
                            state = {key: value for key, value in state.items() if key not in _TOKEN_STATE_FIELDS}
                            if isinstance(state.get('service'), dict):
                                state['service'] = {key: value for key, value in state['service'].items()
                                                    if key not in _TOKEN_STATE_FIELDS}
                            message = pack_json(opcode, state)
                        if any(encoded in message for encoded in encoded_token):
                            raise ProtocolError('Private workspace credential in response')
                        await client.send(message)

                async def transmit():
                    async for message in client:
                        if not isinstance(message, bytes):
                            raise ProtocolError('Binary workspace protocol required')
                        opcode, _ = unpack(message)
                        await upstream.send(hello(message, token) if opcode == OP_HELLO else message)

                tasks = (asyncio.create_task(receive()), asyncio.create_task(transmit()))
                try:
                    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.TimeoutError:
            await client.close(code=1013, reason='Initial workspace HELLO timed out; reconnect to retry')
        except (ValueError, ProtocolError):
            await client.close(code=4001, reason='Local workspace authorization required')
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd else 1011
            await client.close(code=code if code in {1000, 1001, 4001, 1013} else 1011,
                               reason='Local workspace connection ended')
        except Exception:
            await client.close(code=1011, reason='Local workspace connection ended')

    @staticmethod
    def _local_owner_connection(client):
        """Only an actual IPv4 loopback client may omit its owner credential."""
        peer = getattr(client, 'remote_address', None)
        local = getattr(client, 'local_address', None)
        request = getattr(client, 'request', None)
        if not peer or peer[0] != '127.0.0.1' or not local or local[0] != '127.0.0.1' or request is None:
            return False
        try:
            authority = request.headers.get('Host', '')
            return urlsplit('http://' + authority).hostname == '127.0.0.1' and request_allowed(client, request)
        except (AttributeError, ValueError, TypeError, LookupError):
            return False


def _path_id(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]


def _dynamic_runtime_id():
    if not getattr(sys, 'frozen', False):
        return None
    with Path(sys.executable).open('rb') as executable:
        return hashlib.file_digest(executable, 'sha256').hexdigest()


def local_page_url(url: str, *, update_feed: str | None = None, update_root: str | None = None,
                   owner_token_file: Path | None = None, local_workspaces_file: Path | None = None) -> str:
    """Reuse a matching local UI service; never replace an existing terminal daemon."""
    parsed = urlsplit(url)
    backend = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
    parsed_backend = urlsplit(backend)
    if parsed_backend.scheme != "http" or parsed_backend.hostname not in {"127.0.0.1", "localhost", "::1"} or parsed_backend.username or parsed_backend.password:
        raise ValueError("The local frontend requires a loopback HTTP daemon URL")
    version = revision()
    default_owner = Path.home() / ".supermonoagent" / "token"
    owner_path = Path(owner_token_file) if owner_token_file is not None else default_owner
    expected_owner = _path_id(owner_path)
    expected_update = _path_id(Path(update_root)) if update_root is not None else None
    expected_workspaces, _ = _load_local_workspaces(local_workspaces_file, backend, owner_path)

    def ready_url(port):
        return urlunsplit(("http", f"127.0.0.1:{port}", parsed.path,
                           urlencode({**dict(parse_qsl(parsed.query)), "direct": "1"}), parsed.fragment))

    def matches(info):
        owner_id = info.get("owner_token_file_id")
        return (info.get("role") == "frontend" and info.get("backend") == backend and info.get("revision") == version
                and (owner_id == expected_owner or owner_id is None and owner_token_file is None)
                and info.get("local_workspaces_id") == expected_workspaces
                and (update_feed is None or info.get("update_feed") == update_feed)
                and (expected_update is None or info.get("update_root_id") == expected_update))

    available = None
    for port in range(6771, 6789):
        if not port_open("127.0.0.1", port):
            if available is None:
                available = port
            continue
        try:
            info = health(f"http://127.0.0.1:{port}")
            if matches(info):
                return ready_url(port)
        except (OSError, ValueError):
            continue
    entry = ["frontend"] if getattr(sys, "frozen", False) else ["-m", "supermonoagent.frontend"]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

    def command(port):
        argv = [sys.executable, *entry, "--backend", backend, "--port", str(port)]
        if update_feed is not None:
            argv.extend(["--update-feed", update_feed])
        if update_root is not None:
            argv.extend(["--ui-update-dir", update_root])
        if owner_token_file is not None:
            argv.extend(["--owner-token-file", str(Path(owner_token_file).resolve())])
        if local_workspaces_file is not None:
            argv.extend(["--local-workspaces-file", str(Path(local_workspaces_file).absolute())])
        return argv

    endpoints = FrontendEndpointRegistry(default_owner.parent / 'frontend-endpoints')
    if available is None or endpoints.path.exists():
        effective_feed = update_feed if update_feed is not None else default_update_feed()
        effective_root = expected_update or _path_id(default_owner.parent / 'ui-updates' / 'desktop' / 'native'
                                                     / bundled_ui_fingerprint(bundled_ui_files()))
        runtime_id = _dynamic_runtime_id()
        scope = hashlib.sha256(json.dumps([backend, version, expected_owner, effective_root, effective_feed,
                                          expected_workspaces, runtime_id], separators=(',', ':')).encode()).hexdigest()[:32]

        def matches_endpoint(endpoint):
            if endpoint is None:
                return False
            try:
                status = dynamic_health(endpoint['port'])
                return (matches(status) and status.get('owner_token_file_id') == expected_owner
                        and status.get('update_root_id') == effective_root and status.get('update_feed') == effective_feed
                        and status.get('runtime_id') == runtime_id
                        and type(status.get('pid')) is int and type(status.get('port')) is int
                        and all(status.get(key) == endpoint[key] for key in ('pid', 'port', 'instance')))
            except (OSError, ValueError):
                return False

        with endpoints.locked():
            saved = endpoints.load()
            endpoint = saved.get(scope)
            if matches_endpoint(endpoint):
                return ready_url(endpoint['port'])
            if available is None:
                instance = secrets.token_hex(16)
                process = subprocess.Popen([*command(0), '--readiness-id', instance], creationflags=flags,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                endpoint = read_startup(process, instance)
                if matches_endpoint(endpoint):
                    endpoints.save(saved, scope, endpoint)
                    return ready_url(endpoint['port'])
                raise ValueError("The local UI service did not start; existing terminal sessions are still running")

    process = subprocess.Popen(command(available),
                               creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(75):
        if port_open("127.0.0.1", available):
            info = health(f"http://127.0.0.1:{available}")
            if matches(info):
                return ready_url(available)
        if process.poll() is not None:
            break
        time.sleep(0.1)
    raise ValueError("The local UI service did not start; existing terminal sessions are still running")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--update-feed", default=None, help="Independent HTTPS signed UI update manifest")
    parser.add_argument("--ui-update-dir", default=None, help="Verified UI snapshots and rollback state")
    parser.add_argument("--owner-token-file", type=Path, help="Local daemon state's private owner token file")
    parser.add_argument("--local-workspaces-file", type=Path, help="Private registry of additional loopback workspaces")
    parser.add_argument("--readiness-id", help=argparse.SUPPRESS)
    transport_options(parser)
    args = parser.parse_args()
    if args.readiness_id is not None and (args.port != 0 or not re.fullmatch(r'[a-f0-9]{32}', args.readiness_id)):
        parser.error("Invalid dynamic frontend readiness request")
    frontend = Frontend(args.backend, update_root=Path(args.ui_update_dir) if args.ui_update_dir else None,
                        update_feed=args.update_feed, owner_token_file=args.owner_token_file,
                        local_workspaces_file=args.local_workspaces_file)
    frontend.allowed_origins = args.allowed_origin
    context = tls_context(args.tls_cert, args.tls_key)

    async def run():
        try:
            async with serve(frontend.handler, "127.0.0.1", args.port, process_request=frontend.serve_http,
                             ssl=context, max_size=1024 * 1024) as listener:
                if args.readiness_id is not None:
                    endpoint = {'pid': os.getpid(), 'port': listener.sockets[0].getsockname()[1],
                                'instance': args.readiness_id}
                    frontend.dynamic_endpoint = {**endpoint, 'runtime_id': _dynamic_runtime_id()}
                    print(json.dumps(endpoint, separators=(',', ':')), flush=True)
                await asyncio.Future()
        finally:
            await frontend.close_updates()
    asyncio.run(run())


if __name__ == "__main__":
    main()
