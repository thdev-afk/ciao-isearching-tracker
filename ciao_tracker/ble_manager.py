"""Android-only BLE manager selection.

The native foreground service owns tracker GATT connections so monitoring can
continue after the Kivy Activity is closed.
"""
from __future__ import annotations


def create_ble_manager(emit):
    from .ble_android import AndroidBLEManager
    return AndroidBLEManager(emit)
