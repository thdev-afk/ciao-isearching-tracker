"""BLE manager for iSearching-compatible trackers.

All BLE activity runs on a dedicated asyncio thread so the Kivy UI stays responsive.
Only standard Immediate Alert (0x1802/0x2A06) writes are supported. Vendor-specific
writes are deliberately not implemented until the protocol is captured and verified.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Callable, Any

try:
    from bleak import BleakClient, BleakScanner
except Exception:
    BleakClient = None
    BleakScanner = None

BASE = "-0000-1000-8000-00805f9b34fb"
def uuid16(value: str) -> str:
    return f"0000{value.lower()}{BASE}"

BATTERY_UUID = uuid16("2a19")
TX_POWER_UUID = uuid16("2a07")
IMMEDIATE_ALERT_SERVICE = uuid16("1802")
ALERT_LEVEL_UUID = uuid16("2a06")
WATCH_UUIDS = {uuid16("ffe1"), uuid16("ff03"), uuid16("ae02")}
NOTIFY_UUIDS = WATCH_UUIDS | {BATTERY_UUID}


class DesktopBLEManager:
    """Bleak-based BLE scanner/client with a thread-safe event callback."""

    def __init__(self, emit: Callable[[dict[str, Any]], None]):
        self.emit = emit
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._thread_main, name="CiaoBLELoop", daemon=True)
        self.clients: dict[str, Any] = {}
        self._scan_lock = threading.Lock()
        self._scanner = None
        self._scan_future = None
        self._auto_scanner = None
        self._auto_task = None
        self._auto_targets: dict[str, str] = {}
        self._auto_suspended: set[str] = set()
        self._connecting: set[str] = set()
        self._running = True
        self.thread.start()

    def _thread_main(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()
        pending = asyncio.all_tasks(self.loop)
        for task in pending:
            task.cancel()
        if pending:
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self.loop.close()

    def _send(self, kind: str, **data: Any) -> None:
        try:
            self.emit({"type": kind, **data})
        except Exception:
            # A UI callback must never kill the BLE worker.
            pass

    def _submit(self, coroutine) -> None:
        if not self._running:
            coroutine.close()
            return
        asyncio.run_coroutine_threadsafe(coroutine, self.loop)

    def start_scan(self, seconds: int = 10) -> None:
        self._scan_future = asyncio.run_coroutine_threadsafe(self._scan(seconds), self.loop)

    def stop_scan(self) -> None:
        future = self._scan_future
        if future is not None and not future.done():
            future.cancel()

    def set_auto_connect_targets(self, addresses) -> None:
        """Keep a low-duty BLE scan running for saved, unpaused trackers.

        Only exact addresses already saved by the user are eligible. This does
        not pair with or connect to unknown nearby devices.
        """
        cleaned = [str(address).strip() for address in (addresses or []) if str(address).strip()]
        self._submit(self._set_auto_connect_targets(cleaned))

    async def _set_auto_connect_targets(self, addresses: list[str]) -> None:
        self._auto_targets = {address.casefold(): address for address in addresses}
        self._auto_suspended.intersection_update(self._auto_targets.keys())
        if self._auto_targets and (self._auto_task is None or self._auto_task.done()):
            self._auto_task = asyncio.create_task(self._auto_connect_monitor())
        elif not self._auto_targets and self._auto_task is not None:
            self._auto_task.cancel()
            self._auto_task = None

    async def _auto_connect_monitor(self) -> None:
        """Periodically look for known trackers that are not currently connected."""
        if BleakScanner is None:
            self._send("error", message="Automatic reconnect needs Bleak. Install the requirements first.")
            return
        while self._running and self._auto_targets:
            targets = dict(self._auto_targets)
            missing = [address for key, address in targets.items()
                       if key not in self._auto_suspended
                       and not (self.clients.get(address) is not None
                                and getattr(self.clients.get(address), "is_connected", False))
                       and key not in {item.casefold() for item in self._connecting}]
            if not missing:
                await asyncio.sleep(5.0)
                continue
            if not self._scan_lock.acquire(blocking=False):
                await asyncio.sleep(1.0)
                continue

            scanner = None
            seen: set[str] = set()
            try:
                def detected(device, advertisement):
                    address = str(getattr(device, "address", "") or "").strip()
                    if not address:
                        return
                    key = address.casefold()
                    saved_address = self._auto_targets.get(key)
                    if not saved_address or key in self._auto_suspended or key in seen:
                        return
                    seen.add(key)
                    rssi = getattr(advertisement, "rssi", None)
                    if rssi is None:
                        rssi = getattr(device, "rssi", None)
                    name = (getattr(device, "name", None)
                            or getattr(advertisement, "local_name", None)
                            or "Saved tracker")
                    self._send("scan_device", address=saved_address, name=name, rssi=rssi,
                               service_uuids=list(getattr(advertisement, "service_uuids", []) or []),
                               automatic=True)

                scanner = BleakScanner(detection_callback=detected)
                self._auto_scanner = scanner
                await scanner.start()
                await asyncio.sleep(4.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._send("auto_scan_error", message=f"Saved-tracker scan issue: {exc}")
                await asyncio.sleep(4.0)
            finally:
                if scanner is not None:
                    try:
                        await scanner.stop()
                    except Exception:
                        pass
                self._auto_scanner = None
                self._scan_lock.release()
            await asyncio.sleep(6.0)

    async def _scan(self, seconds: int) -> None:
        if BleakScanner is None:
            self._send("error", message="Bleak is missing. Install the requirements first.")
            return
        # The saved-tracker monitor may be in one of its short scan windows.
        # Wait briefly for it to yield instead of leaving the UI's scan state
        # stuck when the user starts a manual scan at the same moment.
        deadline = self.loop.time() + 20.0
        while not self._scan_lock.acquire(blocking=False):
            if self.loop.time() >= deadline:
                self._send("error", message="Bluetooth is busy with automatic reconnect scanning. Try again in a moment.")
                self._send("scan_finished")
                return
            await asyncio.sleep(0.2)
        seen: dict[str, str] = {}

        def detected(device, advertisement):
            address = str(getattr(device, "address", "") or "")
            if not address:
                return
            rssi = getattr(advertisement, "rssi", None)
            if rssi is None:
                rssi = getattr(device, "rssi", None)
            name = (getattr(device, "name", None)
                    or getattr(advertisement, "local_name", None)
                    or "Unnamed BLE device")
            fingerprint = f"{name}|{rssi}"
            if seen.get(address) == fingerprint:
                return
            seen[address] = fingerprint
            self._send("scan_device", address=address, name=name, rssi=rssi,
                       service_uuids=list(getattr(advertisement, "service_uuids", []) or []),
                       automatic=address.casefold() in self._auto_targets)

        scanner = None
        try:
            scanner = BleakScanner(detection_callback=detected)
            self._scanner = scanner
            await scanner.start()
            self._send("scan_started", seconds=seconds)
            await asyncio.sleep(max(2, int(seconds)))
        except Exception as exc:
            self._send("error", message=f"Bluetooth scan failed: {exc}")
        finally:
            if scanner is not None:
                try:
                    await scanner.stop()
                except Exception:
                    pass
            self._scanner = None
            self._scan_lock.release()
            self._send("scan_finished")

    def connect(self, address: str) -> None:
        self._submit(self._connect(address))

    async def _connect(self, address: str) -> None:
        if BleakClient is None:
            self._send("error", message="Bleak is missing. Install the requirements first.")
            return
        existing = self.clients.get(address)
        if existing is not None and getattr(existing, "is_connected", False):
            self._send("connected", address=address)
            return
        key = str(address).casefold()
        if key in {item.casefold() for item in self._connecting}:
            return
        self._connecting.add(address)

        def disconnected(_client):
            self.clients.pop(address, None)
            self._ringing_addresses.discard(address)
            self._send("disconnected", address=address)

        try:
            client = BleakClient(address, disconnected_callback=disconnected, timeout=20)
            await client.connect()
            if not client.is_connected:
                raise RuntimeError("The device did not complete the connection")
            self.clients[address] = client
            self._send("connected", address=address)

            characteristics = []
            readable = []
            for service in client.services:
                for characteristic in service.characteristics:
                    props = list(characteristic.properties)
                    row = {"service": str(service.uuid).lower(),
                           "uuid": str(characteristic.uuid).lower(),
                           "properties": props}
                    characteristics.append(row)
                    if "read" in props:
                        readable.append(characteristic)
            self._send("services", address=address, characteristics=characteristics)

            # Read all readable characteristics, including 2A19, 2A07 and readable vendor fields.
            for characteristic in readable:
                try:
                    value = await client.read_gatt_char(characteristic)
                    self._send("characteristic", address=address,
                               uuid=str(characteristic.uuid).lower(),
                               service_uuid=str(characteristic.service_uuid).lower()
                               if getattr(characteristic, "service_uuid", None) else None,
                               value=bytes(value), operation="read")
                except Exception as exc:
                    self._send("read_error", address=address,
                               uuid=str(characteristic.uuid).lower(), message=str(exc))

            # Listen to the user-identified candidate streams, and battery updates if available.
            for service in client.services:
                for characteristic in service.characteristics:
                    char_uuid = str(characteristic.uuid).lower()
                    props = set(characteristic.properties)
                    if char_uuid not in NOTIFY_UUIDS or not ({"notify", "indicate"} & props):
                        continue
                    try:
                        service_uuid = str(getattr(characteristic, "service_uuid", "") or "").lower() or None
                        def notification_handler(sender, data, a=address, u=char_uuid, svc=service_uuid):
                            self._send("notification", address=a, uuid=u,
                                       service_uuid=svc, value=bytes(data))
                        await client.start_notify(characteristic, notification_handler)
                        self._send("subscribed", address=address, uuid=char_uuid)
                    except Exception as exc:
                        self._send("read_error", address=address, uuid=char_uuid,
                                   message=f"Notify setup failed: {exc}")
        except Exception as exc:
            self.clients.pop(address, None)
            self._send("connect_error", address=address, message=f"Could not connect: {exc}")
        finally:
            self._connecting.discard(address)

    def disconnect(self, address: str) -> None:
        self._submit(self._disconnect(address))

    async def _disconnect(self, address: str) -> None:
        client = self.clients.get(address)
        if client is None:
            self._send("disconnected", address=address)
            return
        try:
            await client.disconnect()
        except Exception as exc:
            self._send("error", message=f"Disconnect issue for {address}: {exc}")
        finally:
            self.clients.pop(address, None)
            self._send("disconnected", address=address)

    def disconnect_all(self) -> None:
        for address in list(self.clients):
            self.disconnect(address)

    def ring_tracker(self, address: str) -> None:
        """Start Immediate Alert level 2 until stop_ring_tracker is called."""
        self._submit(self._ring_tracker(address))

    async def _ring_tracker(self, address: str) -> None:
        if address in self._ringing_addresses:
            return
        client = self.clients.get(address)
        if client is None or not getattr(client, "is_connected", False):
            self._send("ring_error", address=address,
                       message="Connect to this tracker before asking it to ring.")
            return
        try:
            alert_service = client.services.get_service(IMMEDIATE_ALERT_SERVICE)
            if alert_service is None:
                raise RuntimeError("The tracker does not expose the standard Immediate Alert service (1802).")
            characteristic = alert_service.get_characteristic(ALERT_LEVEL_UUID)
            if characteristic is None:
                raise RuntimeError("Immediate Alert characteristic 2A06 was not found under service 1802.")
            response = "write" in characteristic.properties
            await client.write_gatt_char(characteristic, b"\x02", response=response)
            self._ringing_addresses.add(address)
            self._send("ring_started", address=address, method="standard 1802/2A06")
        except Exception as exc:
            self._ringing_addresses.discard(address)
            self._send("ring_error", address=address,
                       message=f"Standard tracker alert failed: {exc}")

    def stop_ring_tracker(self, address: str) -> None:
        self._submit(self._stop_ring_tracker(address))

    async def _stop_ring_tracker(self, address: str) -> None:
        client = self.clients.get(address)
        if client is None or not getattr(client, "is_connected", False):
            self._ringing_addresses.discard(address)
            self._send("ring_error", address=address,
                       message="The tracker is disconnected, so the stop command could not be sent.")
            return
        try:
            alert_service = client.services.get_service(IMMEDIATE_ALERT_SERVICE)
            characteristic = (
                alert_service.get_characteristic(ALERT_LEVEL_UUID)
                if alert_service is not None else None
            )
            if characteristic is None:
                raise RuntimeError("Immediate Alert characteristic 2A06 was not found under service 1802.")
            response = "write" in characteristic.properties
            await client.write_gatt_char(characteristic, b"\x00", response=response)
            self._ringing_addresses.discard(address)
            self._send("ring_stopped", address=address)
        except Exception as exc:
            self._ringing_addresses.discard(address)
            self._send("ring_error", address=address,
                       message=f"Could not stop the tracker alert: {exc}")

    def shutdown(self) -> None:
        if not self._running:
            return
        self._running = False

        async def close_all():
            for scanner in (self._scanner, self._auto_scanner):
                if scanner is not None:
                    try:
                        await scanner.stop()
                    except Exception:
                        pass
            if self._auto_task is not None:
                self._auto_task.cancel()
            for address in list(self._ringing_addresses):
                try:
                    await self._stop_ring_tracker(address)
                except Exception:
                    pass
            for address, client in list(self.clients.items()):
                try:
                    await client.disconnect()
                except Exception:
                    pass
                self.clients.pop(address, None)

        try:
            future = asyncio.run_coroutine_threadsafe(close_all(), self.loop)
            future.result(timeout=4)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        if self.thread.is_alive():
            self.thread.join(timeout=2)
