"""Helpers for presenting observed BLE button-signal captures.

This module deliberately does not infer a vendor command or trigger actions.
It compares observed characteristic UUID + payload pairs only.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable


def short_uuid(value: str) -> str:
    """Return the 16-bit short UUID from a Bluetooth base UUID."""
    text = str(value or "").strip().lower()
    first = text.split("-", 1)[0]
    if len(first) >= 8 and first.startswith("0000"):
        return first[4:8].upper()
    if len(first) >= 4:
        return first[-4:].upper()
    return text[-4:].upper()


def signal_key(event: dict[str, Any]) -> tuple[str, str]:
    return (str(event.get("characteristic", "")).lower(),
            " ".join(str(event.get("payload_hex", "")).upper().split()))


def format_event(event: dict[str, Any]) -> str:
    uuid = str(event.get("characteristic", ""))
    short = short_uuid(uuid)
    payload = str(event.get("payload_hex", "—")) or "—"
    elapsed = int(event.get("elapsed_ms", 0))
    return f"{short}  [{payload}]  +{elapsed} ms"


def describe_capture(events: Iterable[dict[str, Any]]) -> str:
    rows = list(events)
    if not rows:
        return "No notifications captured. Keep the tracker connected and try again."
    rows.sort(key=lambda row: (int(row.get("elapsed_ms", 0)), int(row.get("id", 0))))
    return "\n".join(format_event(row) for row in rows)


def compare_capture_events(single_events: list[dict[str, Any]],
                           double_events: list[dict[str, Any]]) -> str:
    """Describe differences between labelled captures; never claim a decode."""
    if not single_events or not double_events:
        return "Capture one single press and one double press to compare the signals."

    one = Counter(signal_key(event) for event in single_events)
    two = Counter(signal_key(event) for event in double_events)
    only_double = two - one
    only_single = one - two
    if not only_double and not only_single:
        return ("Both captures contained the same characteristic/payload set. "
                "Compare event timing and repeat the captures to check consistency.")

    def render(counter: Counter[tuple[str, str]]) -> str:
        parts = []
        for (characteristic, payload), count in counter.items():
            short = short_uuid(characteristic)
            parts.append(f"{short} [{payload or 'empty'}]" + (f" ×{count}" if count > 1 else ""))
        return ", ".join(parts)

    lines = []
    if only_double:
        lines.append("Only in the double-press capture: " + render(only_double))
    if only_single:
        lines.append("Only in the single-press capture: " + render(only_single))
    lines.append("These are observed differences, not a confirmed button-command decode.")
    return "\n".join(lines)
