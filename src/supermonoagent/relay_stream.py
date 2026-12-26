"""Per-session ordered stream buffer, single-upload fan-out, compression, and control-lane helpers."""
from __future__ import annotations

import asyncio
from collections import deque
import json
import struct
import zlib

# Self-contained opcode constants matching protocol.py so relay_stream works on legacy relay deployments too.
OP_HELLO_OK = 2
OP_OUTPUT = 3
OP_INPUT = 4
OP_SESSIONS = 7
OP_SNAPSHOT = 8
OP_PING = 10
OP_PONG = 11
OP_INPUT_SESSION = 17
OP_TASK_EVENT = 19
OP_DAEMON_LOGS = 20
OP_HISTORY_CONTEXT = 23
OP_RUNTIME_EVENT = 26
OP_DIRECT_SIGNAL = 27

FANOUT_PHONE_ID = 0
MAX_FANOUT_TARGETS = 64
MAX_FANOUT_META = 4096
MAX_FANOUT_RAW_BYTES = 1024 * 1024
COMPRESS_MIN_BYTES = 256
STREAM_SESSION_MAX_BYTES = 512 * 1024
STREAM_SESSION_MAX_FRAMES = 256
STREAM_ROOM_MAX_BYTES = 4 * 1024 * 1024
STREAM_MAX_SESSIONS = 32

# Control opcodes safe to traverse the dedicated control lane without reordering
# against terminal output/snapshot/resize state transitions.
CONTROL_LANE_OPS = frozenset({
    OP_PING,
    OP_PONG,
    OP_INPUT,
    OP_INPUT_SESSION,
    OP_DAEMON_LOGS,
    OP_DIRECT_SIGNAL,
})

# High-priority frames that jump ahead of bulk terminal output on relay->client queues.
PRIORITY_CONTROL_OPS = frozenset({
    OP_HELLO_OK,
    OP_SESSIONS,
    OP_PONG,
    OP_TASK_EVENT,
    OP_DAEMON_LOGS,
    OP_DIRECT_SIGNAL,
    OP_RUNTIME_EVENT,
})


def frame_opcode(frame: bytes) -> int:
    return frame[4] if len(frame) >= 5 else -1


def is_control_lane_frame(frame: bytes) -> bool:
    return frame_opcode(frame) in CONTROL_LANE_OPS


def is_priority_frame(frame: bytes) -> bool:
    return frame_opcode(frame) in PRIORITY_CONTROL_OPS


def extract_stream_meta(frame: bytes) -> tuple[str, int, int, str]:
    """Extract (session_id, seq, epoch, kind) from an OP_HISTORY_CONTEXT or OP_OUTPUT/OP_SNAPSHOT frame."""
    op = frame_opcode(frame)
    if op == OP_HISTORY_CONTEXT and len(frame) > 8:
        sep = frame.find(b'\0', 5)
        if sep > 5 and sep + 3 <= len(frame):
            sid = frame[5:sep].decode('utf-8', errors='ignore')[:64]
            meta_len = struct.unpack_from('<H', frame, sep + 1)[0]
            if sep + 3 + meta_len <= len(frame):
                try:
                    meta = json.loads(frame[sep + 3:sep + 3 + meta_len])
                    return (
                        sid,
                        int(meta.get('end_position') or 0),
                        int(meta.get('epoch') or 0),
                        str(meta.get('kind') or 'output')[:16],
                    )
                except (ValueError, TypeError):
                    return sid, 0, 0, 'output'
    elif op in (3, OP_SNAPSHOT) and len(frame) > 6:
        sep = frame.find(b'\0', 5)
        if sep > 5:
            sid = frame[5:sep].decode('utf-8', errors='ignore')[:64]
            return sid, 0, 0, 'snapshot' if op == OP_SNAPSHOT else 'output'
    return '', 0, 0, ''


def pack_fanout(targets: list[int], frame: bytes, *, compress: bool = True) -> bytes:
    """Pack a single-upload fan-out frame prefixed with phone_id=0."""
    unique_targets = list(dict.fromkeys(int(pid) for pid in targets if 0 < int(pid) <= 0xFFFFFFFF))[:MAX_FANOUT_TARGETS]
    sid, seq, epoch, kind = extract_stream_meta(frame)
    body = frame
    compressed = False
    if compress and len(frame) >= COMPRESS_MIN_BYTES:
        candidate = zlib.compress(frame, level=3)
        if len(candidate) + 16 < len(frame):
            body = candidate
            compressed = True
    meta = {'t': unique_targets}
    if sid:
        meta['s'] = sid
    if seq:
        meta['seq'] = seq
    if epoch:
        meta['ep'] = epoch
    if kind:
        meta['k'] = kind
    if compressed:
        meta['z'] = 1
    meta_bytes = json.dumps(meta, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    return struct.pack('<IH', FANOUT_PHONE_ID, len(meta_bytes)) + meta_bytes + body


def unpack_fanout(payload: bytes) -> tuple[list[int], bytes, dict]:
    """Unpack payload AFTER the 4-byte phone_id=0 prefix. Returns (targets, frame, meta)."""
    if len(payload) < 2:
        raise ValueError('Short fanout header')
    meta_len = struct.unpack_from('<H', payload, 0)[0]
    if meta_len == 0 or meta_len > MAX_FANOUT_META or 2 + meta_len > len(payload):
        raise ValueError('Invalid fanout metadata length')
    meta = json.loads(payload[2:2 + meta_len].decode('utf-8'))
    if not isinstance(meta, dict):
        raise ValueError('Invalid fanout metadata')
    raw_targets = meta.get('t')
    if (not isinstance(raw_targets, list) or not 1 <= len(raw_targets) <= MAX_FANOUT_TARGETS
            or any(type(pid) is not int or not 1 <= pid <= 0xFFFFFFFF for pid in raw_targets)):
        raise ValueError('Invalid fanout targets')
    body = payload[2 + meta_len:]
    if meta.get('z') == 1:
        decomp = zlib.decompressobj()
        frame = decomp.decompress(body, MAX_FANOUT_RAW_BYTES + 1)
        if len(frame) > MAX_FANOUT_RAW_BYTES or decomp.unconsumed_tail:
            raise ValueError('Fanout payload exceeds size limit')
        frame += decomp.flush()
        if len(frame) > MAX_FANOUT_RAW_BYTES:
            raise ValueError('Fanout payload exceeds size limit')
    else:
        if len(body) > MAX_FANOUT_RAW_BYTES:
            raise ValueError('Fanout payload exceeds size limit')
        frame = body
    return raw_targets, frame, meta


class SessionStreamBuffer:
    """Bounded per-room, per-session ordered stream queue for relay-side fan-out and observability."""

    def __init__(self, *, session_max_bytes: int = STREAM_SESSION_MAX_BYTES,
                 room_max_bytes: int = STREAM_ROOM_MAX_BYTES,
                 max_sessions: int = STREAM_MAX_SESSIONS) -> None:
        self._session_max_bytes = session_max_bytes
        self._room_max_bytes = room_max_bytes
        self._max_sessions = max_sessions
        self._sessions: dict[str, deque[tuple[int, int, bytes]]] = {}
        self._session_bytes: dict[str, int] = {}
        self._total_bytes = 0
        self.fanout_frames = 0
        self.fanout_deliveries = 0
        self.wire_bytes_in = 0
        self.raw_bytes_fanned = 0

    def record(self, session_id: str, seq: int, epoch: int, kind: str, frame: bytes,
               *, wire_bytes: int, deliveries: int) -> None:
        self.fanout_frames += 1
        self.fanout_deliveries += deliveries
        self.wire_bytes_in += wire_bytes
        self.raw_bytes_fanned += len(frame) * deliveries
        if not session_id:
            return
        if session_id not in self._sessions:
            if len(self._sessions) >= self._max_sessions:
                oldest = next(iter(self._sessions))
                self.drop_session(oldest)
            self._sessions[session_id] = deque()
            self._session_bytes[session_id] = 0
        buf = self._sessions[session_id]
        if kind == 'snapshot':
            self._total_bytes -= self._session_bytes[session_id]
            buf.clear()
            self._session_bytes[session_id] = 0
        size = len(frame)
        if size <= self._session_max_bytes:
            buf.append((seq, epoch, frame))
            self._session_bytes[session_id] += size
            self._total_bytes += size
            while (len(buf) > STREAM_SESSION_MAX_FRAMES
                   or self._session_bytes[session_id] > self._session_max_bytes):
                _, _, old = buf.popleft()
                self._session_bytes[session_id] -= len(old)
                self._total_bytes -= len(old)
            while self._total_bytes > self._room_max_bytes and self._sessions:
                largest = max(self._session_bytes, key=self._session_bytes.get)
                target_buf = self._sessions[largest]
                if target_buf:
                    _, _, old = target_buf.popleft()
                    self._session_bytes[largest] -= len(old)
                    self._total_bytes -= len(old)
                else:
                    self.drop_session(largest)

    def replay_after(self, session_id: str, seq: int, epoch: int) -> list[bytes]:
        buf = self._sessions.get(session_id)
        if not buf:
            return []
        return [frame for item_seq, item_ep, frame in buf if item_ep == epoch and item_seq > seq]

    def drop_session(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)
        removed = self._session_bytes.pop(session_id, 0)
        self._total_bytes = max(0, self._total_bytes - removed)

    def clear(self) -> None:
        self._sessions.clear()
        self._session_bytes.clear()
        self._total_bytes = 0

    def stats(self) -> dict:
        return {
            'sessions': len(self._sessions),
            'buffered_bytes': self._total_bytes,
            'fanout_frames': self.fanout_frames,
            'fanout_deliveries': self.fanout_deliveries,
            'wire_bytes_in': self.wire_bytes_in,
            'raw_bytes_fanned': self.raw_bytes_fanned,
        }


class PriorityFrameQueue:
    """Drop-in asyncio.Queue-compatible two-lane queue so control frames beat bulk output."""

    def __init__(self, maxsize: int = 32, *, control_maxsize: int = 64) -> None:
        self._maxsize = maxsize
        self._control_maxsize = control_maxsize
        self._control: deque[bytes] = deque()
        self._data: deque[bytes] = deque()
        self._event = asyncio.Event()

    def qsize(self) -> int:
        return len(self._data)

    def empty(self) -> bool:
        return not self._control and not self._data

    def full(self) -> bool:
        return self._maxsize > 0 and len(self._data) >= self._maxsize

    def put_nowait(self, item: bytes) -> None:
        if isinstance(item, bytes) and is_priority_frame(item):
            if len(self._control) >= self._control_maxsize:
                self._control.popleft()
            self._control.append(item)
            self._event.set()
            return
        if self.full():
            raise asyncio.QueueFull
        self._data.append(item)
        self._event.set()

    def drop_oldest_data(self) -> bool:
        if not self._data:
            return False
        self._data.popleft()
        if not self._control and not self._data:
            self._event.clear()
        return True

    def get_nowait(self) -> bytes:
        if self._control:
            item = self._control.popleft()
        elif self._data:
            item = self._data.popleft()
        else:
            raise asyncio.QueueEmpty
        if not self._control and not self._data:
            self._event.clear()
        return item

    async def get(self) -> bytes:
        while not self._control and not self._data:
            self._event.clear()
            await self._event.wait()
        return self.get_nowait()
