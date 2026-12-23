"""GATT connection handling. Writes: On speed, port mode (Off/On/Schedule) and schedule times.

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
    PARAM_MODE,
    PARAM_ON,
    PARAM_PORT_STATE,
    PARAM_PORTS,
    PARAM_SCHEDULE,
    PORT_MODES,
    WRITE_UUID,
    build_led_level_write,
    build_mode_write,
    build_on_speed_write,
    build_read_request,
    build_schedule_write,
    expected_frame_length,
    find_block,
    is_status_packet,
    on_byte_auto_level,
    on_byte_speed,
    parse_frame,
    parse_ports,
    port_level_now,
    parse_schedule,
    parse_status,
    parse_tlv,
    write_result_ok,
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
        self.ports: dict[int, dict[str, int]] = {}
        self.ports_time: float = 0.0
        self._ports_listeners: list[Callable[[], None]] = []
        self._refresh_task: asyncio.Task | None = None
        self.adv_raw: str | None = None
        self.port_count = 8

    # -- listeners -------------------------------------------------------
    @callback
    def async_add_listener(self, update: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(update)

        @callback
        def _remove() -> None:
            self._listeners.remove(update)

        return _remove

    def async_add_ports_listener(self, update: Callable[[], None]) -> Callable[[], None]:
        """Called whenever the port list (current levels) was read."""
        self._ports_listeners.append(update)

        @callback
        def _remove() -> None:
            self._ports_listeners.remove(update)

        return _remove

    @callback
    def async_refresh_ports_soon(self) -> None:
        """Read the current levels right away and again after 3 and 10 s (after a write)."""
        if self._refresh_task and not self._refresh_task.done():
            self._refresh_task.cancel()

        async def _run() -> None:
            last = 0.0
            for delay in (0.5, 3, 10):
                await asyncio.sleep(delay - last)
                last = delay
                try:
                    await self.async_read_ports(max_age=0)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug("Refreshing the port levels failed: %s", err)

        self._refresh_task = self._hass.async_create_background_task(_run(), "acinfinity_ble port refresh")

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

    # -- requests --------------------------------------------------------
    def _next_sequence(self) -> int:
        self._sequence = (self._sequence + 1) & 0xFFFF or 1
        return self._sequence

    async def _transact(self, client: BleakClient, request: bytes) -> tuple[bytes | None, list[str]]:
        """Send one frame and wait for the matching response. Caller holds the lock."""
        self._buffer = bytearray()
        self._notifications = []
        self._response = self._hass.loop.create_future()
        try:
            _LOGGER.debug("TX %s", request.hex(" "))
            await client.write_gatt_char(WRITE_UUID, request, response=True)
            try:
                return await asyncio.wait_for(self._response, RESPONSE_TIMEOUT), self._notifications
            except TimeoutError:
                return None, self._notifications
        finally:
            self._response = None
            self._notifications = None

    def _decode(self, raw: bytes, sequence: int) -> dict[str, Any]:
        frame = parse_frame(raw)
        return {
            "response": frame.raw.hex(" "),
            "sequence_ok": frame.sequence == sequence,
            "header_crc_ok": frame.header_crc_ok,
            "body_crc_ok": frame.body_crc_ok,
            "flags": frame.flags,
            "command": frame.command,
            "payload": frame.payload.hex(" "),
            "blocks": parse_tlv(frame.payload),
        }

    async def _read_locked(self, client: BleakClient, port: int, ids: list[int]) -> dict[str, Any]:
        sequence = self._next_sequence()
        request = build_read_request(port, ids, sequence)
        result: dict[str, Any] = {"address": self._address, "port": port, "ids": ids, "request": request.hex(" ")}
        raw, notifications = await self._transact(client, request)
        if raw is None:
            result["error"] = "no complete response frame within timeout"
            result["notifications"] = notifications
            _LOGGER.warning("No complete response from %s: %s", self._address, notifications)
            return result
        result.update(self._decode(raw, sequence))
        return result

    async def async_read(self, port: int, ids: list[int]) -> dict[str, Any]:
        """Send a READ request for `ids` on `port` and return the decoded answer."""
        async with self._lock:
            temporary = not self.connected
            client = await self._ensure_connected()
            try:
                result = await self._read_locked(client, port, ids)
            finally:
                if temporary and not self._keep_connected:
                    await self._disconnect()
            _LOGGER.info("read_port result: %s", result)
            return result

    async def async_set_on_speed(self, port: int, speed: int) -> dict[str, Any]:
        """Change only the speed nibble of the On block of `port`.

        Reads the current On byte first, writes it back with the new speed and
        reads it again to verify. The level of the automatic modes is kept.
        """
        current, write, after_byte = await self._async_write_on_byte(
            port, lambda on_byte, seq: build_on_speed_write(port, on_byte, speed, seq)
        )
        result = {
            "address": self._address,
            "port": port,
            "speed_requested": speed,
            "on_byte_before": f"{current[0]:02x}",
            "speed_before": on_byte_speed(current[0]),
            "write": write,
            "on_byte_after": after_byte.hex() if after_byte else None,
            "speed_after": on_byte_speed(after_byte[0]) if after_byte else None,
        }
        # the level of the automatic modes (low nibble) must be untouched
        result["success"] = (
            result["speed_after"] == speed and after_byte is not None and (after_byte[0] & 0x0F) == (current[0] & 0x0F)
        )
        _LOGGER.info("set_fan_speed result: %s", result)
        self.async_refresh_ports_soon()
        return result

    async def _async_write_on_byte(self, port: int, make_request) -> tuple[bytes, dict[str, Any], bytes | None]:
        """Read the On byte of `port`, write make_request(on_byte, seq), read it back."""
        async with self._lock:
            temporary = not self.connected
            client = await self._ensure_connected()
            try:
                before = await self._read_locked(client, port, [PARAM_ON])
                if "error" in before or not (before["header_crc_ok"] and before["body_crc_ok"]):
                    raise RuntimeError(f"could not read the current On byte of port {port}: {before}")
                current = find_block(before["blocks"], PARAM_ON)
                if current is None or len(current) != 1:
                    raise RuntimeError(f"port {port} returned no On block: {before['blocks']}")

                sequence = self._next_sequence()
                request = make_request(current[0], sequence)
                raw, notifications = await self._transact(client, request)
                if raw is None:
                    write: dict[str, Any] = {"error": "no response to write", "notifications": notifications}
                else:
                    write = self._decode(raw, sequence)
                    write["accepted"] = write_result_ok(bytes.fromhex(write["payload"]))
                write["request"] = request.hex(" ")

                after = await self._read_locked(client, port, [PARAM_ON])
                after_byte = find_block(after.get("blocks", []), PARAM_ON)
            finally:
                if temporary and not self._keep_connected:
                    await self._disconnect()
        return current, write, after_byte

    async def async_set_led_level(self, port: int, level: int) -> dict[str, Any]:
        """Set the level of the On mode and of the automatic modes (Schedule) of `port` to `level`.

        One write of block 0x12 with both nibbles; verified by reading back.
        """
        current, write, after_byte = await self._async_write_on_byte(
            port, lambda _on_byte, seq: build_led_level_write(port, level, seq)
        )
        result = {
            "address": self._address,
            "port": port,
            "level_requested": level,
            "on_byte_before": f"{current[0]:02x}",
            "write": write,
            "on_byte_after": after_byte.hex() if after_byte else None,
        }
        result["success"] = after_byte is not None and len(after_byte) == 1 and after_byte[0] == (level << 4) | level
        _LOGGER.info("set_led_level result: %s", result)
        self.async_refresh_ports_soon()
        return result

    async def async_set_port_mode(self, port: int, mode: int) -> dict[str, Any]:
        """Switch the active mode of `port` to Off, On or Schedule.

        Reads the mode first, writes it and reads it again to verify. The
        settings of each mode (speed, schedule times) are not written.
        """
        async with self._lock:
            temporary = not self.connected
            client = await self._ensure_connected()
            try:
                before = await self._read_locked(client, port, [PARAM_MODE])
                if "error" in before or not (before["header_crc_ok"] and before["body_crc_ok"]):
                    raise RuntimeError(f"could not read the current mode of port {port}: {before}")
                current = find_block(before["blocks"], PARAM_MODE)
                if current is None or len(current) != 1:
                    raise RuntimeError(f"port {port} returned no mode block: {before['blocks']}")

                sequence = self._next_sequence()
                request = build_mode_write(port, mode, sequence)
                raw, notifications = await self._transact(client, request)
                if raw is None:
                    write: dict[str, Any] = {"error": "no response to write", "notifications": notifications}
                else:
                    write = self._decode(raw, sequence)
                    write["accepted"] = write_result_ok(bytes.fromhex(write["payload"]))
                write["request"] = request.hex(" ")

                after = await self._read_locked(client, port, [PARAM_MODE])
                after_byte = find_block(after.get("blocks", []), PARAM_MODE)
            finally:
                if temporary and not self._keep_connected:
                    await self._disconnect()

            result = {
                "address": self._address,
                "port": port,
                "mode_requested": PORT_MODES.get(mode, mode),
                "mode_before": PORT_MODES.get(current[0], current[0]),
                "write": write,
                "mode_after": PORT_MODES.get(after_byte[0], after_byte[0]) if after_byte else None,
            }
            result["success"] = bool(after_byte) and after_byte[0] == mode
            _LOGGER.info("set_port_mode result: %s", result)
            self.async_refresh_ports_soon()
            return result

    async def async_read_light(self, port: int) -> dict[str, Any]:
        """Mode and schedule times of `port` in one read."""
        result = await self.async_read(port, [PARAM_MODE, PARAM_ON, PARAM_SCHEDULE])
        if "error" in result or not (result.get("header_crc_ok") and result.get("body_crc_ok")):
            raise RuntimeError(f"could not read port {port}: {result}")
        mode = find_block(result["blocks"], PARAM_MODE)
        sched = find_block(result["blocks"], PARAM_SCHEDULE)
        on_block = find_block(result["blocks"], PARAM_ON)
        on_byte = on_block[0] if on_block is not None and len(on_block) == 1 else None
        times = parse_schedule(sched) if sched is not None else None
        return {
            "level": on_byte_auto_level(on_byte) if on_byte is not None else None,
            "on_level": on_byte_speed(on_byte) if on_byte is not None else None,
            "mode": PORT_MODES.get(mode[0], f"unknown_{mode[0]}") if mode else None,
            "on": times[0] if times else None,
            "off": times[1] if times else None,
            "raw": sched.hex(" ") if sched is not None else None,
        }

    async def async_read_ports(self, max_age: float = 50) -> dict[int, dict[str, int]]:
        """Type and current level of every port (block 0x07), at most one read per `max_age` seconds."""
        if self.ports and time.monotonic() - self.ports_time < max_age:
            return self.ports
        result = await self.async_read(1, [PARAM_PORTS])
        if "error" in result or not (result.get("header_crc_ok") and result.get("body_crc_ok")):
            raise RuntimeError(f"could not read the ports: {result}")
        block = find_block(result["blocks"], PARAM_PORTS)
        if block is None:
            raise RuntimeError(f"no port list in answer: {result['blocks']}")
        self.ports = parse_ports(block)
        self.ports_time = time.monotonic()
        for update in list(self._ports_listeners):
            update()
        return self.ports

    async def async_read_level_now(self, port: int) -> int | None:
        """Level `port` outputs right now (block 0x03)."""
        result = await self.async_read(port, [PARAM_PORT_STATE])
        if "error" in result or not (result.get("header_crc_ok") and result.get("body_crc_ok")):
            raise RuntimeError(f"could not read port {port}: {result}")
        block = find_block(result["blocks"], PARAM_PORT_STATE)
        return port_level_now(block) if block is not None else None

    async def async_set_schedule(self, port: int, on: int, off: int) -> dict[str, Any]:
        """Write the schedule times of `port` and verify them by reading back.

        Only block 0x17 is written; the active mode is not changed.
        """
        async with self._lock:
            temporary = not self.connected
            client = await self._ensure_connected()
            try:
                before = await self._read_locked(client, port, [PARAM_SCHEDULE])
                if "error" in before or not (before["header_crc_ok"] and before["body_crc_ok"]):
                    raise RuntimeError(f"could not read the schedule of port {port}: {before}")
                current = find_block(before["blocks"], PARAM_SCHEDULE)
                if current is None or parse_schedule(current) is None:
                    raise RuntimeError(f"port {port} returned no valid schedule block: {before['blocks']}")

                sequence = self._next_sequence()
                request = build_schedule_write(port, on, off, sequence)
                raw, notifications = await self._transact(client, request)
                if raw is None:
                    write: dict[str, Any] = {"error": "no response to write", "notifications": notifications}
                else:
                    write = self._decode(raw, sequence)
                    write["accepted"] = write_result_ok(bytes.fromhex(write["payload"]))
                write["request"] = request.hex(" ")

                after = await self._read_locked(client, port, [PARAM_SCHEDULE])
                after_block = find_block(after.get("blocks", []), PARAM_SCHEDULE)
            finally:
                if temporary and not self._keep_connected:
                    await self._disconnect()

            after_times = parse_schedule(after_block) if after_block is not None else None
            result = {
                "address": self._address,
                "port": port,
                "requested": [on, off],
                "before": list(parse_schedule(current)),
                "write": write,
                "after": list(after_times) if after_times else None,
            }
            result["success"] = after_times == (on, off)
            _LOGGER.info("set_schedule result: %s", result)
            self.async_refresh_ports_soon()
            return result
