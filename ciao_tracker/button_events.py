"""Ciao tracker button mapping and click-sequence detection.

Confirmed observation for this tracker:
- FFE1 notifications are emitted when the physical button is pressed.
- 2A19 is the standard Battery Level characteristic, not a button event.

A double press is therefore inferred from two FFE1 notifications received
within a short time window. No vendor command bytes are sent or inferred.
"""
from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any

BASE_SUFFIX = "-0000-1000-8000-00805f9b34fb"
SINGLE_PRESS_UUID = "0000ffe1" + BASE_SUFFIX
BATTERY_UUID = "00002a19" + BASE_SUFFIX
BATTERY_SERVICE_UUID = "0000180f" + BASE_SUFFIX
DEFAULT_DOUBLE_PRESS_WINDOW_MS = 450


def normalize_uuid(value: str | None) -> str:
    return str(value or "").strip().lower()


def classify_button_notification(characteristic_uuid: str | None) -> str | None:
    """Return 'press' only for the confirmed FFE1 event stream.

    In particular, 2A19 is intentionally *not* classified as a button signal.
    """
    return "press" if normalize_uuid(characteristic_uuid) == SINGLE_PRESS_UUID else None


def is_battery_notification(characteristic_uuid: str | None,
                            service_uuid: str | None = None) -> bool:
    """Identify the standard Battery Level characteristic without ambiguity."""
    if normalize_uuid(characteristic_uuid) != BATTERY_UUID:
        return False
    service = normalize_uuid(service_uuid)
    return not service or service == BATTERY_SERVICE_UUID


def button_mapping_description(window_ms: int = DEFAULT_DOUBLE_PRESS_WINDOW_MS) -> str:
    return (
        "Confirmed: each physical press produces an FFE1 notification. "
        f"Two FFE1 notifications within {int(window_ms)} ms are interpreted as a double press. "
        "2A19 remains Battery Level only and never triggers a button action."
    )


@dataclass
class _PendingPress:
    address: str
    characteristic_uuid: str
    service_uuid: str | None
    payload: bytes
    received_at: float


class ButtonPressSequencer:
    """Turn one FFE1 event into single or double gestures using event timing.

    ``feed`` queues a first press. A second press from the same tracker inside
    the configured window returns a double event immediately. ``flush`` emits
    pending single presses after the window has elapsed. Pending state is kept
    per tracker so simultaneous tags do not interfere with one another.
    """

    def __init__(self, window_ms: int = DEFAULT_DOUBLE_PRESS_WINDOW_MS):
        self.window_seconds = max(180, min(900, int(window_ms))) / 1000.0
        self._pending: dict[str, _PendingPress] = {}

    def feed(self, address: str, characteristic_uuid: str, payload: bytes = b"",
             service_uuid: str | None = None, now: float | None = None) -> list[dict[str, Any]]:
        if classify_button_notification(characteristic_uuid) != "press":
            return []
        stamp = time.monotonic() if now is None else float(now)
        key = str(address)
        current = _PendingPress(
            address=key,
            characteristic_uuid=normalize_uuid(characteristic_uuid),
            service_uuid=normalize_uuid(service_uuid) or None,
            payload=bytes(payload),
            received_at=stamp,
        )
        prior = self._pending.get(key)
        events: list[dict[str, Any]] = []
        if prior is not None:
            elapsed = stamp - prior.received_at
            if 0 <= elapsed <= self.window_seconds:
                self._pending.pop(key, None)
                events.append({
                    "address": key,
                    "action": "double",
                    "uuid": current.characteristic_uuid,
                    "service_uuid": current.service_uuid,
                    "value": current.payload,
                    "first_value": prior.payload,
                    "press_count": 2,
                    "elapsed_ms": int(round(elapsed * 1000)),
                })
                return events
            # If the event loop was delayed, do not lose the earlier single tap.
            self._pending.pop(key, None)
            events.append(self._single_event(prior))
        self._pending[key] = current
        return events

    def flush(self, now: float | None = None) -> list[dict[str, Any]]:
        stamp = time.monotonic() if now is None else float(now)
        ready: list[dict[str, Any]] = []
        for address, pending in list(self._pending.items()):
            if stamp - pending.received_at >= self.window_seconds:
                self._pending.pop(address, None)
                ready.append(self._single_event(pending))
        return ready

    def clear(self, address: str | None = None) -> None:
        if address is None:
            self._pending.clear()
        else:
            self._pending.pop(str(address), None)

    @staticmethod
    def _single_event(pending: _PendingPress) -> dict[str, Any]:
        return {
            "address": pending.address,
            "action": "single",
            "uuid": pending.characteristic_uuid,
            "service_uuid": pending.service_uuid,
            "value": pending.payload,
            "press_count": 1,
            "elapsed_ms": 0,
        }
