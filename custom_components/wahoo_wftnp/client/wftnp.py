"""Wahoo Fitness TNP (WFTNP) client helpers."""

from __future__ import annotations

import asyncio
import socket
import struct
import uuid
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from zeroconf import ServiceBrowser, ServiceListener, Zeroconf


from .ftms import FTMSClient, FTMSError


# ---------------------------
# WFTNP framing
# Header: Version, MsgType, Seq, RespCode, DataLen(u16 BE)
# MsgType:
#   1 discover services
#   2 discover characteristics
#   3 read characteristic
#   4 write characteristic
#   5 enable notifications
#   6 notification (unsolicited)
# ---------------------------

WFTNP_VERSION = 1
_HDR_STRUCT = struct.Struct("!BBBBH")  # network byte order for DataLen (uint16)


class WFTNPError(FTMSError):
    """Generic WFTNP error."""


@dataclass(frozen=True)
class DiscoveredDevice:
    name: str
    host: str
    port: int
    properties: Dict[str, str]


class _WahooTNPListener(ServiceListener):
    def __init__(self) -> None:
        self._found: asyncio.Queue[DiscoveredDevice] = asyncio.Queue()

    def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        pass

    def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        info = zc.get_service_info(type_, name)
        if not info:
            return

        props: Dict[str, str] = {}
        for k, v in (info.properties or {}).items():
            try:
                ks = k.decode("utf-8", "ignore")
            except Exception:
                continue
            try:
                vs = v.decode("utf-8", "ignore")
            except Exception:
                vs = repr(v)
            props[ks] = vs

        dev = DiscoveredDevice(
            name=name,
            host=(info.server or "").rstrip("."),
            port=info.port,
            properties=props,
        )
        try:
            self._found.put_nowait(dev)
        except asyncio.QueueFull:
            pass

    def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
        self.add_service(zc, type_, name)


class WFTNPClient(FTMSClient):
    """
    Wi-Fi client for Wahoo/compatible WFTNP (DIRCON / wahoo-fitness-tnp).
    WFTNP is effectively BLE GATT tunneled over TCP.
    """

    def __init__(self, host: str, port: int) -> None:
        super().__init__()
        self._host = host
        self._port = port
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._seq: int = 0
        self._pending: Dict[Tuple[int, int], asyncio.Future[Tuple[int, bytes]]] = {}

        self._rx_task: Optional[asyncio.Task[None]] = None

    # --------- discovery ----------

    @staticmethod
    async def discover(timeout: float = 3.0) -> Dict[str, DiscoveredDevice]:
        zc = Zeroconf()
        listener = _WahooTNPListener()
        stype = "_wahoo-fitness-tnp._tcp.local."
        ServiceBrowser(zc, stype, listener)

        found: Dict[str, DiscoveredDevice] = {}

        async def drain() -> None:
            while True:
                dev = await listener._found.get()
                found[dev.name] = dev

        drain_task = asyncio.create_task(drain())
        try:
            await asyncio.sleep(timeout)
        finally:
            drain_task.cancel()
            try:
                await drain_task
            except asyncio.CancelledError:
                pass
            zc.close()

        return found

    # --------- connection / IO ----------

    async def connect(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(
            self._host, self._port
        )

        # reduce latency (best-effort)
        sock = self._writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        self._rx_task = asyncio.create_task(self._rx_loop())

    async def close(self) -> None:
        if self._rx_task:
            self._rx_task.cancel()
            try:
                await self._rx_task
            except (
                asyncio.CancelledError,
                asyncio.IncompleteReadError,
                ConnectionError,
                WFTNPError,
            ):
                pass
            self._rx_task = None

        if self._writer:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except ConnectionError:
                pass

        self._reader = None
        self._writer = None
        for future in self._pending.values():
            if not future.done():
                future.set_exception(WFTNPError("TCP connection closed"))
        self._pending.clear()
        self._reset_ftms_state()

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFF
        return self._seq

    async def _rx_loop(self) -> None:
        assert self._reader is not None

        while True:
            hdr = await self._reader.readexactly(_HDR_STRUCT.size)
            ver, mtype, seq, resp, dlen = _HDR_STRUCT.unpack(hdr)
            data = await self._reader.readexactly(dlen) if dlen else b""

            if ver != WFTNP_VERSION:
                raise WFTNPError(f"Unsupported WFTNP version {ver}")

            if mtype == 6:
                # notification: 16-byte char UUID + value
                if len(data) >= 16:
                    char_uuid = uuid.UUID(bytes=data[:16])
                    value = data[16:]

                    self._handle_notification(char_uuid, value)
                continue

            fut = self._pending.pop((mtype, seq), None)
            if fut and not fut.done():
                fut.set_result((resp, data))

    async def _request(self, mtype: int, payload: bytes) -> Tuple[int, bytes]:
        assert self._writer is not None

        seq = self._next_seq()
        hdr = _HDR_STRUCT.pack(WFTNP_VERSION, mtype, seq, 0, len(payload))
        fut: asyncio.Future[Tuple[int, bytes]] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[(mtype, seq)] = fut

        self._writer.write(hdr + payload)
        await self._writer.drain()

        resp_code, data = await fut
        if resp_code != 0:
            raise WFTNPError(
                f"WFTNP request failed: type={mtype} resp_code={resp_code}"
            )
        return resp_code, data

    # --------- WFTNP operations ----------

    async def discover_services(self) -> list[uuid.UUID]:
        _, data = await self._request(1, b"")
        if len(data) % 16 != 0:
            raise WFTNPError(f"Malformed Discover Services response len={len(data)}")
        return [uuid.UUID(bytes=data[i : i + 16]) for i in range(0, len(data), 16)]

    async def discover_characteristics(
        self, service_uuid: uuid.UUID
    ) -> Dict[uuid.UUID, int]:
        _, data = await self._request(2, service_uuid.bytes)
        if len(data) < 16:
            raise WFTNPError("Malformed Discover Characteristics response")

        svc = uuid.UUID(bytes=data[:16])
        if svc != service_uuid:
            raise WFTNPError(
                f"Discover Characteristics mismatch svc={svc} expected={service_uuid}"
            )

        recs = data[16:]
        if len(recs) % 17 != 0:
            raise WFTNPError(f"Malformed characteristic records len={len(recs)}")

        out: Dict[uuid.UUID, int] = {}
        for i in range(0, len(recs), 17):
            cu = uuid.UUID(bytes=recs[i : i + 16])
            props = recs[i + 16]
            out[cu] = (
                props  # READ=0x01 WRITE=0x02 NOTIFY=0x04 (as commonly used in WFTNP)
            )
        return out

    async def read_characteristic(self, char_uuid: uuid.UUID) -> bytes:
        _, data = await self._request(3, char_uuid.bytes)
        if len(data) < 16:
            raise WFTNPError("Malformed Read Characteristic response")
        cu = uuid.UUID(bytes=data[:16])
        if cu != char_uuid:
            raise WFTNPError("Read Characteristic UUID mismatch")
        return data[16:]

    async def write_characteristic(self, char_uuid: uuid.UUID, value: bytes) -> None:
        await self._request(4, char_uuid.bytes + value)

    async def enable_notifications(
        self, char_uuid: uuid.UUID, enable: bool = True
    ) -> None:
        await self._request(5, char_uuid.bytes + (b"\x01" if enable else b"\x00"))
