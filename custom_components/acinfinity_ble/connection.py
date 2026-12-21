"""GATT connection handling. Still read-only: only READ requests are ever built.

The connection can be kept open ("keep connected" switch). While connected the
controller pushes a status packet about once a second, which feeds the status
sensors. read_port reuses the open connection or connects just for the request.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import random
import time
from typing import Any

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant, callback

from .const import RECONNECT_DELAY, RESPONSE_TIMEOUT
from .protocol import (
    FRAME_START,
    NOTIFY_UUID,
    WRITE_UUID,
    build_read_request,
    expected_frame_length,
    is_status_packet,
    parse_frame,
    parse_status,
    parse_tlv,
)

_LOGGER = logging.getLogger(__name__)


class ACInfinityConnection:
    """Owns the BLE client of one controller."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        self._hass = hass
        self._address = address
        self._lock = asyncio.Lock()
        self._sequence = random.randint(1, 0x7FFF)
        self._client: BleakClient | None = None
        self._keep_connected = False
        self._reconnect_task: asyncio.Task | None = None
        self._closing = False
        self._listeners: list[Callable[[], None]] = []
        # response assembly for a pending read
        self._buffer = bytearray()
        self._response: asyncio.Future[bytes] | None = None
        self._notifications: list[str] | None = None
        # latest status
        self.status: dict[str, float] = {}
        self.status_raw: str | None = None
        self.status_time: float = 0.0
        self.port_count = 8

    # -- listeners -------------------------------------------------------
    @callback
    def async_add_listener(self, update: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(update)

        @callback
        def _remove() -> None:
            self._listeners.remove(update)

        return _remove

    @callback
    def _notify_listeners(self) -> None:
        for update in list(self._listeners):
            update()

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    @property
    def keep_connected(self) -> bool:
        return self._keep_connected

    # -- connection management -------------------------------------------
    async def async_set_keep_connected(self, keep: bool) -> None:
        self._keep_connected = keep
        if keep:
            self._schedule_reconnect(0)
        else:
            if self._reconnect_task:
                self._reconnect_task.cancel()
                self._reconnect_task = None
            async with self._lock:
                await self._disconnect()
        self._notify_listeners()

    async def async_shutdown(self) -> None:
        self._closing = True
        self._keep_connected = False
        if self._reconnect_task:
            self._reconnect_task.cancel()
            self._reconnect_task = None
        async with self._lock:
            await self._disconnect()

    def _schedule_reconnect(self, delay: float) -> None:
        if self._closing or not self._keep_connected:
            return
        if self._reconnect_task and not self._reconnect_task.done():
            return
        self._reconnect_task = self._hass.async_create_background_task(
            self._reconnect(delay), f"acinfinity_ble reconnect {self._address}"
        )

    async def _reconnect(self, delay: float) -> None:
        await asyncio.sleep(delay)
        try:
            async with self._lock:
                await self._ensure_connected()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Connecting to %s failed: %s; retry in %ss", self._address, err, RECONNECT_DELAY)
            self._reconnect_task = None
            self._schedule_reconnect(RECONNECT_DELAY)
            return
        self._reconnect_task = None

    async def _ensure_connected(self) -> BleakClient:
        """Connect if needed. Caller holds the lock."""
        if self.connected:
            return self._client  # type: ignore[return-value]
        ble_device = bluetooth.async_ble_device_from_address(self._hass, self._address, connectable=True)
        if ble_device is None:
            raise RuntimeError(f"{self._address} is not reachable by any connectable Bluetooth adapter or proxy")
        client = await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            self._address,
            disconnected_callback=self._on_disconnected,
            max_attempts=3,
            ble_device_callback=lambda: bluetooth.async_ble_device_from_address(
                self._hass, self._address, connectable=True
            )
            or ble_device,
        )
        await client.start_notify(NOTIFY_UUID, self._on_notify)
        self._client = client
        _LOGGER.info("Connected to %s", self._address)
        self._notify_listeners()
        return client

    async def _disconnect(self) -> None:
        """Disconnect. Caller holds the lock."""
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Disconnect from %s failed: %s", self._address, err)
        self._notify_listeners()

    def _on_disconnected(self, client: BleakClient) -> None:
        if client is not self._client:
            return
        _LOGGER.info("Disconnected from %s", self._address)
        self._client = None
        self._hass.loop.call_soon_threadsafe(self._after_disconnect)

    @callback
    def _after_disconnect(self) -> None:
        self._notify_listeners()
        self._schedule_reconnect(RECONNECT_DELAY)

    # -- notifications ---------------------------------------------------
    def _on_notify(self, _char: BleakGATTCharacteristic, data: bytearray) -> None:
        packet = bytes(data)
        if is_status_packet(packet):
            values = parse_status(packet, self.port_count)
            self.status_raw = packet[4:].hex(" ")
            self.status_time = time.monotonic()
            if values is not None:
                self.status = values
            self._notify_listeners()
            return
        if self._response is None or self._response.done():
            return
        if self._notifications is not None:
            self._notifications.append(packet.hex(" "))
        if not self._buffer and (not packet or packet[0] != FRAME_START):
            return
        self._buffer.extend(packet)
        total = expected_frame_length(bytes(self._buffer))
        if total is not None and len(self._buffer) >= total:
            self._response.set_result(bytes(self._buffer[:total]))

    # -- read request ----------------------------------------------------
    def _next_sequence(self) -> int:
        self._sequence = (self._sequence + 1) & 0xFFFF or 1
        return self._sequence

    async def async_read(self, port: int, ids: list[int]) -> dict[str, Any]:
        """Send a READ request for `ids` on `port` and return the decoded answer."""
        async with self._lock:
            temporary = not self.connected
            client = await self._ensure_connected()
            sequence = self._next_sequence()
            request = build_read_request(port, ids, sequence)
            self._buffer = bytearray()
            self._notifications = []
            self._response = self._hass.loop.create_future()
            result: dict[str, Any] = {
                "address": self._address,
                "port": port,
                "ids": ids,
                "request": request.hex(" "),
            }
            try:
                _LOGGER.debug("TX %s", request.hex(" "))
                await client.write_gatt_char(WRITE_UUID, request, response=True)
                try:
                    raw = await asyncio.wait_for(self._response, RESPONSE_TIMEOUT)
                except TimeoutError:
                    result["error"] = "no complete response frame within timeout"
                    result["notifications"] = self._notifications
                    _LOGGER.warning("No complete response from %s: %s", self._address, self._notifications)
                    return result
            finally:
                self._response = None
                self._notifications = None
                if temporary and not self._keep_connected:
                    await self._disconnect()

            frame = parse_frame(raw)
            result.update(
                response=frame.raw.hex(" "),
                sequence_ok=frame.sequence == sequence,
                header_crc_ok=frame.header_crc_ok,
                body_crc_ok=frame.body_crc_ok,
                flags=frame.flags,
                command=frame.command,
                payload=frame.payload.hex(" "),
                blocks=parse_tlv(frame.payload),
            )
            _LOGGER.info("read_port result: %s", result)
            return result
