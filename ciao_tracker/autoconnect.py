"""Pure helpers for saved-tracker automatic connection policy."""
from __future__ import annotations
from typing import Iterable, Mapping, Any


def eligible_auto_connect_addresses(
    trackers: Iterable[Mapping[str, Any]],
    suspended: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return saved tracker addresses eligible for automatic connection.

    Paused trackers and trackers the user manually disconnected during this app
    session are excluded. The function is platform independent for easy testing.
    """
    blocked = {str(address).strip().casefold() for address in suspended}
    addresses: list[str] = []
    seen: set[str] = set()
    for tracker in trackers:
        address = str(tracker.get("address") or "").strip()
        if not address:
            continue
        key = address.casefold()
        if key in blocked or key in seen or bool(tracker.get("paused", 0)):
            continue
        seen.add(key)
        addresses.append(address)
    return tuple(addresses)
