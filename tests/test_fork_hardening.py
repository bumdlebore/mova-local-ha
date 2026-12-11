"""Fork hardening (bumdlebore/mova-local-ha): the robot port and the map frame decoder.

Kept in one file so the fork's changes stay apart from upstream's tests when upstream releases are merged.
"""
import asyncio
import base64
import ssl
import time
import zlib

import pytest
from conftest import DID, Client, client_ssl, running

from mova_local import frames
from mova_local import mqtt_codec as m

ROBOT = f"device_{DID}"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 10))


async def _closed_by_broker(reader, within):
    """True when the broker closes the connection within `within` seconds."""
    try:
        return await asyncio.wait_for(reader.read(), within) == b""
    except (ConnectionError, ssl.SSLError):
        return True
    except TimeoutError:
        return False


# 1. With integration_api off and every robot pinned to device_ip, other addresses never reach TLS or MQTT parsing.


def test_other_address_closed_before_tls(tls_files):
    async def go():
        async with running(tls_files, device_ip="192.0.2.1", integration_api=False) as (b, port):
            with pytest.raises((ssl.SSLError, ConnectionError, asyncio.IncompleteReadError)):
                r, w = await asyncio.open_connection("127.0.0.1", port, ssl=client_ssl())
                w.write(m.build_connect(ROBOT))
                await r.read()
            assert b.peer_counters()["127.0.0.1"] == {"tcp_accepted": 1, "tls_failed": 0}
    run(go())


def test_pinned_address_still_connects_with_integration_api_off(tls_files):
    async def go():
        async with running(tls_files, device_ip="127.0.0.1", integration_api=False) as (b, port):
            robot = await Client.open(port, ROBOT)
            assert robot.connack.return_code == 0 and b.robot_online
    run(go())


def test_unpinned_second_robot_keeps_every_address_open(tls_files):
    async def go():
        async with running(tls_files, device_ip="192.0.2.1", integration_api=False) as (b, port):
            b.add_robot(device_ip="")  # cannot be told apart by address: the listener must stay open
            second = await Client.open(port, "device_4242")  # takes the unpinned second slot
            assert second.connack.return_code == 0
    run(go())


def test_integration_api_on_keeps_other_addresses_open(tls_files):
    async def go():
        async with running(tls_files, device_ip="192.0.2.1", integration_api=True) as (b, port):
            c = await Client.open(port, "p_" + "0" * 32)
            assert c.connack.return_code == 0
    run(go())


# 2. Before CONNECT, a connection gets a few KiB and one deadline, not 2 MiB and a fresh timeout per read.


def test_large_declared_packet_before_connect_is_dropped(tls_files):
    async def go():
        async with running(tls_files) as (b, port):
            r, w = await asyncio.open_connection("127.0.0.1", port, ssl=client_ssl())
            w.write(b"\x10" + bytes([0x80, 0x80, 0x40]))  # CONNECT declaring 1 MiB
            for _ in range(4):
                w.write(b"\0" * 8192)
            await w.drain()
            assert await _closed_by_broker(r, 2)
    run(go())


def test_connect_deadline_is_total_not_per_read(tls_files, monkeypatch):
    from mova_local import broker as broker_mod
    monkeypatch.setattr(broker_mod, "CONNECT_TIMEOUT", 0.6)

    async def go():
        async with running(tls_files) as (b, port):
            r, w = await asyncio.open_connection("127.0.0.1", port, ssl=client_ssl())
            w.write(b"\x10\x64")  # CONNECT declaring 100 bytes, then one byte at a time
            started = time.monotonic()
            closed = False
            for _ in range(15):
                w.write(b"\0")
                await w.drain()
                if await _closed_by_broker(r, 0.2):
                    closed = True
                    break
            assert closed and time.monotonic() - started < 1.5
    run(go())


def test_connect_and_subscribe_in_one_write_still_work(tls_files):
    async def go():
        async with running(tls_files) as (b, port):
            topic = f"/ctrl/{DID}/#"
            raw = m.build_connect(ROBOT, "user-placeholder", "pw-placeholder", 30) + m.build_subscribe(1, [(topic, 1)])
            robot = await Client.open(port, ROBOT, raw_connect=raw)
            assert robot.connack.return_code == 0 and b.robot_online
    run(go())


# 3. A map frame may not inflate past a cap (a zlib bomb from the robot port or an upload).


def _encoded(raw):
    return base64.b64encode(zlib.compress(raw)).decode()


def test_oversized_frame_is_refused():
    bomb = _encoded(b"\0" * (40 << 20))  # about 40 KiB on the wire, 40 MiB inflated
    with pytest.raises(ValueError):
        frames.decode(bomb)
    with pytest.raises(ValueError):
        frames.with_map_id(bomb, 3)


def test_large_real_sized_frame_still_decodes():
    width = height = 2000  # 100 m x 100 m at a 50 mm grid
    header = frames._HEADER.pack(1, 2, 0, 0, 0, 0, 0, 0, 0, 50, width, height, 0, 0)
    frame = frames.decode(_encoded(header + bytes(width * height) + b'{"ok":1}'))
    assert (frame.width, frame.height, frame.tail) == (width, height, b'{"ok":1}')


def test_truncated_frame_is_still_refused():
    text = _encoded(frames._HEADER.pack(*[0] * 14) + b"pixels")
    raw = base64.b64decode(text)[:-6]
    with pytest.raises(ValueError):
        frames.decode(base64.b64encode(raw).decode())
