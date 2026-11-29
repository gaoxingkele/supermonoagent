"""Private record transport over the optional WebRTC responder's stdio."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
from pathlib import Path
import struct
import subprocess


CHUNK_BYTES = 16 * 1024
MAX_RECORD_BYTES = 1024 * 1024
_LINE_BYTES = 128 * 1024
_SIZE = struct.Struct('<I')


class DirectPeerClosed(Exception):
    """The peer or its private bridge can no longer carry records."""


class RecordReader:
    def __init__(self):
        self.pending = bytearray()

    def feed(self, chunk: bytes) -> list[bytes]:
        if not 0 < len(chunk) <= CHUNK_BYTES:
            raise DirectPeerClosed('invalid_direct_chunk')
        self.pending.extend(chunk)
        records = []
        offset = 0
        while len(self.pending) - offset >= _SIZE.size:
            size, = _SIZE.unpack_from(self.pending, offset)
            if not 0 < size <= MAX_RECORD_BYTES:
                raise DirectPeerClosed('invalid_direct_record')
            start = offset + _SIZE.size
            end = start + size
            if end > len(self.pending):
                break
            records.append(bytes(self.pending[start:end]))
            offset = end
        del self.pending[:offset]
        return records


def record_chunks(record: bytes):
    if not 0 < len(record) <= MAX_RECORD_BYTES:
        raise DirectPeerClosed('invalid_direct_record')
    view = memoryview(_SIZE.pack(len(record)) + record)
    for offset in range(0, len(view), CHUNK_BYTES):
        yield view[offset:offset + CHUNK_BYTES]


class DirectPeer:
    def __init__(self, process):
        self.process = process
        self._reader = RecordReader()
        self._records = iter(())
        self._write_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._open = False
        self._closed = False
        self._reading = None

    @classmethod
    async def negotiate(cls, executable: Path, offer: str, ice_servers: tuple[str, ...]):
        # STA credentials and unrelated app state never enter this process.
        inherited = {'SYSTEMROOT', 'WINDIR', 'TMP', 'TEMP'}
        env = {key: value for key, value in os.environ.items() if key.upper() in inherited}
        process = await asyncio.create_subprocess_exec(str(executable), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env,
            limit=_LINE_BYTES, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        peer = cls(process)
        try:
            await peer._command({'op': 'offer', 'sdp': offer, 'ice_servers': list(ice_servers)})
            event = await peer._event()
            if set(event) != {'op', 'sdp'} or event['op'] != 'answer' or not isinstance(event['sdp'], str):
                raise DirectPeerClosed('invalid_direct_answer')
            return peer, event['sdp']
        except BaseException:
            await peer.close()
            raise

    async def _command(self, body):
        data = (json.dumps(body, separators=(',', ':')) + '\n').encode('ascii')
        if len(data) > _LINE_BYTES or self.process.stdin.is_closing():
            raise DirectPeerClosed('direct_peer_unavailable')
        try:
            self.process.stdin.write(data)
            await asyncio.wait_for(self.process.stdin.drain(), 5)
        except (OSError, asyncio.TimeoutError):
            raise DirectPeerClosed('direct_peer_unavailable') from None

    async def _event(self):
        if self._closed:
            raise DirectPeerClosed('direct_peer_unavailable')
        reader = self._reading = asyncio.create_task(self.process.stdout.readline())
        try:
            line = await reader
            event = json.loads(line)
        except asyncio.CancelledError:
            if self._closed:
                raise DirectPeerClosed('direct_peer_unavailable') from None
            raise
        except (ValueError, OSError):
            raise DirectPeerClosed('direct_peer_unavailable') from None
        finally:
            self._reading = None
        if not isinstance(event, dict) or event.get('op') == 'closed':
            raise DirectPeerClosed('direct_peer_unavailable')
        return event

    async def recv(self):
        if self._closed:
            raise DirectPeerClosed('direct_peer_unavailable')
        while (record := next(self._records, None)) is None:
            event = await self._event()
            if not self._open and event == {'op': 'open'}:
                self._open = True
                continue
            if not self._open or set(event) != {'op', 'data'} or event['op'] != 'message':
                raise DirectPeerClosed('invalid_direct_message')
            try:
                chunk = base64.b64decode(event['data'], validate=True)
            except (ValueError, TypeError, binascii.Error):
                raise DirectPeerClosed('invalid_direct_chunk') from None
            self._records = iter(self._reader.feed(chunk))
        return record

    async def send(self, record):
        if not self._open:
            raise DirectPeerClosed('direct_peer_unavailable')
        async with self._write_lock:
            for chunk in record_chunks(record):
                await self._command({'op': 'send', 'data': base64.b64encode(chunk).decode('ascii')})

    async def close(self):
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            if self._reading is not None:
                self._reading.cancel()
                await asyncio.gather(self._reading, return_exceptions=True)
            self.process.stdin.close()
            # A full stdout pipe can prevent process.wait() from completing
            # even after the child exits. Drain without retaining its bytes.
            async def drain():
                while await self.process.stdout.read(CHUNK_BYTES):
                    pass

            drained = asyncio.create_task(drain())
            stopped = asyncio.create_task(self.process.wait())
            try:
                try:
                    await asyncio.wait_for(asyncio.shield(stopped), 1)
                except asyncio.TimeoutError:
                    if self.process.returncode is None:
                        try:
                            self.process.kill()
                        except ProcessLookupError:
                            pass
                await asyncio.wait_for(asyncio.gather(stopped, drained), 2)
            finally:
                for task in (stopped, drained):
                    task.cancel()
                await asyncio.gather(stopped, drained, return_exceptions=True)
