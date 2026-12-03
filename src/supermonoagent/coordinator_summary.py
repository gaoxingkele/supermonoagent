"""A bounded authority projection without reading PTY or Journal contents."""
from heapq import nsmallest
import os
from pathlib import Path

from .coordinator_contract import MAX_EVIDENCE, digest


_STATES = frozenset({'starting', 'ready', 'running', 'waiting_permission',
                     'error', 'ended', 'closing', 'ambiguous'})
_PROVIDERS = frozenset({'codex', 'claude'})
_PRIORITY = {'waiting_permission': 0, 'error': 1, 'ambiguous': 2}


class ProjectSummary:
    def __init__(self, hub, events, root):
        self.hub, self.events = hub, events
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir() or self.root == self.root.parent:
            raise ValueError('invalid project directory')
        self.identity = os.path.normcase(str(self.root))

    def evidence(self, group, session_id=None):
        targets = self.hub.sessions
        sessions = targets.values() if session_id is None else (targets.get(session_id),)
        return nsmallest(MAX_EVIDENCE, self._matching(sessions, group), key=lambda item: (
            _PRIORITY.get(item['status'], 4), item['session_id']))

    def _matching(self, sessions, group):
        for session in sessions:
            if session is None or session.stop.is_set():
                continue
            window = self.hub.windows.get(session.window_id)
            if (window is None or window.group_id != group.id
                    or os.path.normcase(os.path.abspath(session.cwd)) != self.identity):
                continue
            snapshot = self.events.committed_snapshot(session)
            revision = snapshot['revision'] if snapshot else 0
            status = snapshot['state'] if snapshot else 'unknown'
            provider = snapshot['provider'] if snapshot else None
            identity = [session.id, session.window_id, session.process_generation,
                        group.id, self.events.runtime_epoch, revision]
            yield {
                'evidence_id': digest(identity)[:32], 'session_id': session.id, 'window_id': session.window_id,
                'source_type': 'managed_runtime' if snapshot else 'session_directory',
                'status': ('waiting_permission' if snapshot and snapshot['waiting_permission'] else
                           status if status in _STATES else 'unknown'),
                'provider': provider if provider in _PROVIDERS else 'unknown', 'revision': revision,
            }
