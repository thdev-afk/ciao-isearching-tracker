"""Select native Android BLE or desktop Bleak based on the running platform."""
from __future__ import annotations
import os


def create_ble_manager(emit):
    if os.environ.get("ANDROID_ARGUMENT"):
        from .ble_android import AndroidBLEManager
        return AndroidBLEManager(emit)
    from .ble_desktop import DesktopBLEManager
    return DesktopBLEManager(emit)
