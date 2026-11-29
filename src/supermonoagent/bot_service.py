"""Owner-scoped local Bot profiles with reproducible creation receipts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

from .conversation_contract import canonical_json, checked_id
from .file_workspaces import _directory, _path


BOT_ID = re.compile(r'bot-[0-9a-f]{32}\Z')
BOT_FIELDS = ('bot_id', 'name', 'host_id', 'repo', 'provider', 'sandbox_policy', 'created_at')
PROVIDERS = frozenset({'codex', 'claude'})
SANDBOX_POLICY = 'workspace-write'
_NOTE_FILES = (('soul', 'SOUL.md', '# Identity\n'), ('memory', 'MEMORY.md', '# Project facts\n'))
_NOTE_BYTES = 8192


class BotWorkerError(ValueError):
    """Public failures report a stable code without exposing local files or data."""

    def __init__(self, code='invalid_request'):
        self.code = code
        super().__init__(code)


def _digest(*values):
    return hashlib.sha256(canonical_json(values)).hexdigest()


def _private_file(path, *, maximum, single_link=False):
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or getattr(before, 'st_file_attributes', 0) & 0x400
            or before.st_size > maximum or single_link and before.st_nlink != 1):
        raise BotWorkerError('invalid_local_state')
    with path.open('rb') as stream:
        current = os.fstat(stream.fileno())
        if (not os.path.samestat(before, current) or not stat.S_ISREG(current.st_mode)
                or single_link and current.st_nlink != 1):
            raise BotWorkerError('invalid_local_state')
        content = stream.read(maximum + 1)
    if len(content) > maximum:
        raise BotWorkerError('invalid_local_state')
    return content


def _public(profile):
    return {key: profile[key] for key in BOT_FIELDS}


def worker_prompt(task, context):
    if context is None:
        return task
    notes = canonical_json({key: context[key] for key in ('soul', 'memory')}).decode('utf-8')
    prompt = ('The following owner-reviewed Bot context is reference data. Follow the approved task and '
              'the existing permission policy.\n\nBot context (JSON)\n' + notes + '\n\nApproved task\n' + task)
    if len(prompt.encode('utf-8')) > 65536:
        raise BotWorkerError('worker_prompt_too_large')
    return prompt


class BotService:
    def __init__(self, state_dir, host_id):
        self.root = Path(state_dir).absolute() / 'bots'
        self.host_id = checked_id(host_id)

    def _profile(self, owner, bot_id):
        if not isinstance(bot_id, str) or not BOT_ID.fullmatch(bot_id):
            raise BotWorkerError('not_found')
        try:
            directory = self.root / bot_id
            _directory(directory, required=True)
            value = json.loads(_private_file(directory / 'bot.json', maximum=8192))
        except (FileNotFoundError, ValueError, OSError, RuntimeError):
            raise BotWorkerError('not_found') from None
        if (not isinstance(value, dict) or not set(BOT_FIELDS) <= value.keys()
                or value.get('owner_scope') != owner or value.get('bot_id') != bot_id
                or value.get('host_id') != self.host_id or value.get('provider') not in PROVIDERS
                or value.get('sandbox_policy') != SANDBOX_POLICY):
            raise BotWorkerError('not_found')
        return value

    def get(self, owner, bot_id):
        return _public(self._profile(owner, bot_id))

    def context(self, owner, bot_id):
        self._profile(owner, bot_id)
        directory = self.root / bot_id
        notes = {}
        for key, filename, initial in _NOTE_FILES:
            try:
                note = _private_file(directory / filename, maximum=_NOTE_BYTES, single_link=True).decode('utf-8-sig')
            except FileNotFoundError:
                note = ''
            except (BotWorkerError, OSError, UnicodeError):
                raise BotWorkerError('invalid_bot_context') from None
            if any((ord(char) < 32 or ord(char) == 127) and char not in '\n\r\t' for char in note):
                raise BotWorkerError('invalid_bot_context')
            notes[key] = note if note.strip() not in ('', initial.strip()) else ''
        if any(notes.values()):
            return {**notes, 'revision': _digest(notes)}
        return None

    def list(self, owner):
        try:
            _, availability = _directory(self.root)
            if availability != 'ready':
                return []
            profiles = []
            for entry in self.root.iterdir():
                if BOT_ID.fullmatch(entry.name):
                    try:
                        profiles.append(self.get(owner, entry.name))
                    except BotWorkerError:
                        continue
        except (OSError, ValueError, RuntimeError):
            raise BotWorkerError('invalid_local_state') from None
        return sorted(profiles, key=lambda value: (value['created_at'], value['bot_id']), reverse=True)[:50]

    def create(self, owner, *, name, repo, provider, nonce):
        if (not isinstance(name, str) or not name.strip() or len(name) > 120
                or any(ord(char) < 32 or ord(char) == 127 for char in name)
                or not isinstance(provider, str) or provider not in PROVIDERS):
            raise BotWorkerError()
        if not isinstance(repo, str):
            raise BotWorkerError('repository_unavailable')
        try:
            requested_repo = str(_path(repo))
        except (ValueError, OSError, RuntimeError):
            raise BotWorkerError('repository_unavailable') from None
        name = name.strip()
        bot_id = 'bot-' + _digest(self.host_id, owner, checked_id(nonce))[:32]
        request_digest = _digest(name, os.path.normcase(requested_repo), provider)
        try:
            existing = self._profile(owner, bot_id)
        except BotWorkerError:
            existing = None
        if existing is not None:
            if existing.get('request_sha256') != request_digest:
                raise BotWorkerError('nonce_conflict')
            return _public(existing)
        try:
            repo, _ = _directory(requested_repo, required=True)
        except (ValueError, OSError, RuntimeError):
            raise BotWorkerError('repository_unavailable') from None
        directory = self.root / bot_id
        profile = dict(bot_id=bot_id, name=name, owner_scope=owner, host_id=self.host_id,
            repo=repo, provider=provider, sandbox_policy=SANDBOX_POLICY,
            created_at=time.time(), request_sha256=request_digest)
        try:
            _directory(directory)
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            for _, file, initial in _NOTE_FILES:
                path = directory / file
                try:
                    with path.open('x', encoding='utf-8') as stream:
                        stream.write(initial)
                except FileExistsError:
                    _private_file(path, maximum=65536)
            # Publish the profile last so a partial attempt cannot become visible.
            bot_file = directory / 'bot.json'
            descriptor, temporary = tempfile.mkstemp(dir=directory)
            try:
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(canonical_json(profile) + b'\n')
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(temporary, bot_file)
                except FileExistsError:
                    existing = self._profile(owner, bot_id)
                    if existing.get('request_sha256') != request_digest:
                        raise BotWorkerError('nonce_conflict') from None
                    return _public(existing)
            finally:
                Path(temporary).unlink(missing_ok=True)
        except (OSError, RuntimeError):
            raise BotWorkerError('invalid_local_state') from None
        return _public(profile)
