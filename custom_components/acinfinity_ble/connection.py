"""GATT connection handling. Version 0.1 only sends READ requests."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import RESPONSE_TIMEOUT
from .protocol import (
    FRAME_MAGIC,
    NOTIFY_UUID,
    WRITE_UUID,
    build_read_request,
    expected_frame_length,
    parse_frame,
    parse_tlv,
)

_LOGGER = logging.getLogger(__name__)


class ACInfinityConnection:
    """Connect on demand, send one read request, collect the answer, disconnect."""

    def __init__(self, hass: HomeAssistant, address: str) -> None:
        self._hass = hass
        self._address = address
        self._lock = asyncio.Lock()
        self._sequence = random.randint(1, 0x7FFF)

    def _next_sequence(self) -> int:
        self._sequence = (self._sequence + 1) & 0xFFFF or 1
        return self._sequence

    async def async_read(self, port: int, ids: list[int]) -> dict[str, Any]:
        """Send a read request for `ids` on `port` and return the decoded answer."""
        async with self._lock:
            ble_device = bluetooth.async_ble_device_from_address(self._hass, self._address, connectable=True)
            if ble_device is None:
                raise RuntimeError(f"{self._address} is not reachable by any connectable Bluetooth adapter or proxy")

            sequence = self._next_sequence()
            request = build_read_request(port, ids, sequence)
            buffer = bytearray()
            notifications: list[str] = []
            done = asyncio.Event()

            def _on_notify(_char: BleakGATTCharacteristic, data: bytearray) -> None:
                notifications.append(bytes(data).hex(" "))
                if not buffer and not bytes(data).startswith(FRAME_MAGIC):
                    return  # ignore anything that is not the start of a frame
                buffer.extend(data)
                total = expected_frame_length(bytes(buffer))
                if total is not None and len(buffer) >= total:
                    done.set()

            client = await establish_connection(
                BleakClientWithServiceCache, ble_device, self._address, max_attempts=3
            )
            try:
                await client.start_notify(NOTIFY_UUID, _on_notify)
                _LOGGER.debug("TX %s", request.hex(" "))
                await client.write_gatt_char(WRITE_UUID, request, response=True)
                try:
                    await asyncio.wait_for(done.wait(), RESPONSE_TIMEOUT)
                except TimeoutError:
                    pass
                try:
                    await client.stop_notify(NOTIFY_UUID)
                except Exception:  # noqa: BLE001
                    pass
            finally:
                await client.disconnect()

            result: dict[str, Any] = {
                "address": self._address,
                "port": port,
                "ids": ids,
                "request": request.hex(" "),
                "notifications": notifications,
            }
            if not done.is_set():
                result["error"] = "no complete response frame within timeout"
                _LOGGER.warning("No complete response from %s: %s", self._address, notifications)
                return result

            frame = parse_frame(bytes(buffer))
            result.update(
                response=frame.raw.hex(" "),
                sequence_ok=frame.sequence == sequence,
                header_crc_ok=frame.header_crc_ok,
                body_crc_ok=frame.body_crc_ok,
                command=frame.command,
                payload=frame.payload.hex(" "),
                blocks=parse_tlv(frame.payload),
            )
            _LOGGER.info("read_port result: %s", result)
            return result
