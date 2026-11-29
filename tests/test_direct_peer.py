"""Verify the byte protocol shared by the optional Pion and browser peers."""
import asyncio
import os
from pathlib import Path
import struct
import sys

import pytest

from supermonoagent.direct_peer import CHUNK_BYTES, MAX_RECORD_BYTES, DirectPeer, DirectPeerClosed, RecordReader, record_chunks


def test_records_survive_coalesced_headers_and_fragmented_payloads():
    values = [b'a', bytes(range(256)) * 190, b'end']
    wire = b''.join(chunk for value in values for chunk in record_chunks(value))
    reader = RecordReader()
    assert reader.feed(wire[:2]) == []
    received = [record for offset in range(2, len(wire), CHUNK_BYTES - 3)
                for record in reader.feed(wire[offset:offset + CHUNK_BYTES - 3])]
    assert received == values
    assert not reader.pending


@pytest.mark.parametrize('invalid', [b'', b'x' * (CHUNK_BYTES + 1), struct.pack('<I', 0),
                                     struct.pack('<I', MAX_RECORD_BYTES + 1)])
def test_inbound_rejects_unsupported_chunk_and_record_lengths(invalid):
    with pytest.raises(DirectPeerClosed):
        RecordReader().feed(invalid)


def test_close_reaps_peer_with_unread_stdout():
    async def run():
        process = await asyncio.create_subprocess_exec(sys.executable, '-c',
            'import sys;sys.stdout.buffer.write(b"x" * 1048576);sys.stdout.buffer.flush()',
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=16_384)
        peer = DirectPeer(process)
        await asyncio.sleep(.25)
        await asyncio.wait_for(peer.close(), 3)
        assert process.returncode is not None

    asyncio.run(run())


def test_signed_off_browser_and_native_peer_exchange_without_stun():
    path = os.environ.get('SMA_QA_DIRECT_PEER')
    if not path or not Path(path).is_file():
        pytest.skip('Optional native direct responder is not configured')
    playwright = pytest.importorskip('playwright.async_api')
    asyncio.run(_round_trip(playwright, Path(path).resolve()))


async def _round_trip(playwright, executable):
    transport = Path(__file__).resolve().parents[1] / 'src/supermonoagent/static/direct-transport.js'
    peer = None

    async def exchange(offer):
        nonlocal peer
        assert peer is None
        peer, answer = await DirectPeer.negotiate(executable, offer, ())
        return {'sdp': answer}

    async with playwright.async_playwright() as runtime:
        browser = await runtime.chromium.launch(channel='msedge', headless=True)
        try:
            page = await browser.new_page()
            await page.add_script_tag(path=transport)
            await page.expose_function('exchangeDirect', exchange)
            await page.evaluate('''async () => {
                const {socket} = await SmaDirectTransport.open({exchange: window.exchangeDirect});
                window.direct = socket;
                window.response = new Promise(resolve => {socket.onmessage = event =>
                    resolve(Array.from(new Uint8Array(event.data)));});
                socket.send(Uint8Array.from({length: 50001}, (_, offset) => offset % 251));
            }''')
            assert peer is not None
            assert await asyncio.wait_for(peer.recv(), 8) == bytes(i % 251 for i in range(50_001))
            outgoing = bytes(i % 239 for i in range(48_375))
            await peer.send(outgoing)
            assert bytes(await page.evaluate('window.response')) == outgoing
            await page.evaluate('window.direct.close()')
        finally:
            if peer is not None:
                await peer.close()
            await browser.close()
