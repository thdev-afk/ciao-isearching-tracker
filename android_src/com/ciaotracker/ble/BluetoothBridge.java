package com.ciaotracker.ble;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothDevice;
import android.bluetooth.BluetoothGatt;
import android.bluetooth.BluetoothGattCallback;
import android.bluetooth.BluetoothGattCharacteristic;
import android.bluetooth.BluetoothGattDescriptor;
import android.bluetooth.BluetoothGattService;
import android.bluetooth.BluetoothManager;
import android.bluetooth.BluetoothProfile;
import android.bluetooth.le.BluetoothLeScanner;
import android.bluetooth.le.ScanCallback;
import android.bluetooth.le.ScanResult;
import android.content.Context;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Queue;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Native Android BLE bridge used by the Kivy/Pyjnius application.
 *
 * Safe operations in V1:
 * - Scan and connect to BLE peripherals.
 * - Discover GATT services/characteristics.
 * - Read characteristics marked readable by the tracker.
 * - Subscribe to FFE1, FF03, AE02 and Battery Level notifications where available.
 * - Use the Bluetooth SIG Immediate Alert service 1802/2A06 for an explicit tracker ring.
 *
 * There is deliberately no generic write method and no vendor-specific write path.
 */
public final class BluetoothBridge {
    public interface EventListener {
        void onScan(String address, String name, int rssi);
        void onScanFinished();
        void onConnected(String address);
        void onDisconnected(String address, int status);
        void onConnectFailed(String address, String message);
        void onServices(String address, String servicesText);
        void onCharacteristic(String address, String serviceUuid, String uuid,
                              byte[] value, String operation, int status);
        void onRing(String address, String state);
        void onRingFailed(String address, String message);
        void onError(String message);
    }

    private static final UUID CCCD = UUID.fromString("00002902-0000-1000-8000-00805f9b34fb");
    private static final UUID IMMEDIATE_ALERT_SERVICE = UUID.fromString("00001802-0000-1000-8000-00805f9b34fb");
    private static final UUID ALERT_LEVEL = UUID.fromString("00002a06-0000-1000-8000-00805f9b34fb");
    private static final Set<UUID> NOTIFY_UUIDS;
    static {
        Set<UUID> set = new HashSet<>();
        set.add(UUID.fromString("0000ffe1-0000-1000-8000-00805f9b34fb"));
        set.add(UUID.fromString("0000ff03-0000-1000-8000-00805f9b34fb"));
        set.add(UUID.fromString("0000ae02-0000-1000-8000-00805f9b34fb"));
        set.add(UUID.fromString("00002a19-0000-1000-8000-00805f9b34fb"));
        NOTIFY_UUIDS = Collections.unmodifiableSet(set);
    }

    private final Context context;
    private BluetoothAdapter adapter;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Map<String, BluetoothGatt> gatts = new ConcurrentHashMap<>();
    private final Map<String, Queue<Runnable>> operationQueues = new ConcurrentHashMap<>();
    private final Set<String> operationBusy = Collections.newSetFromMap(new ConcurrentHashMap<String, Boolean>());
    private final Set<String> ringingAddresses = ConcurrentHashMap.newKeySet();
    private volatile EventListener listener;
    private BluetoothLeScanner scanner;
    private ScanCallback scanCallback;

    public BluetoothBridge(Context context) {
        this.context = context.getApplicationContext();
        BluetoothAdapter selectedAdapter = null;
        try {
            BluetoothManager manager = (BluetoothManager) this.context.getSystemService(Context.BLUETOOTH_SERVICE);
            selectedAdapter = manager == null ? null : manager.getAdapter();
        } catch (SecurityException ignored) {
            // Runtime Nearby Devices permission may not have been granted yet.
            // Scanner access is deliberately deferred until the user starts a scan.
        } catch (RuntimeException ignored) {
            // Keep the service alive; startScan() reports the actionable failure.
        }
        this.adapter = selectedAdapter;
        this.scanner = null;
    }

    private synchronized BluetoothAdapter getAdapterSafely() {
        if (adapter != null) return adapter;
        try {
            BluetoothManager manager = (BluetoothManager) context.getSystemService(Context.BLUETOOTH_SERVICE);
            adapter = manager == null ? null : manager.getAdapter();
        } catch (SecurityException ex) {
            // The bridge may be created before the first-launch permission flow.
            // Retry adapter lookup the next time a Bluetooth action is requested.
            return null;
        } catch (RuntimeException ex) {
            return null;
        }
        return adapter;
    }

    public boolean isAvailable() {
        try {
            BluetoothAdapter current = getAdapterSafely();
            return current != null && current.isEnabled();
        } catch (SecurityException ex) {
            return false;
        }
    }

    public void startScan(EventListener eventListener, int seconds) {
        this.listener = eventListener;
        try {
            BluetoothAdapter currentAdapter = getAdapterSafely();
            if (currentAdapter == null || !currentAdapter.isEnabled()) {
                error("Bluetooth is unavailable or switched off. Turn Bluetooth on and try Nearby Scan again.");
                finishScan();
                return;
            }
            // getBluetoothLeScanner() is permission-protected on modern Android.
            // It must run here, after the UI has obtained BLUETOOTH_SCAN permission,
            // not in the service constructor during app startup.
            scanner = currentAdapter.getBluetoothLeScanner();
            if (scanner == null) {
                error("Android did not provide a BLE scanner. Make sure Bluetooth is on.");
                finishScan();
                return;
            }
            stopScanInternal();
            scanCallback = new ScanCallback() {
                @Override public void onScanResult(int callbackType, ScanResult result) {
                    try {
                        if (listener == null || result == null || result.getDevice() == null) return;
                        BluetoothDevice device = result.getDevice();
                        String name = null;
                        if (result.getScanRecord() != null) name = result.getScanRecord().getDeviceName();
                        if (name == null || name.isEmpty()) {
                            try { name = device.getName(); } catch (SecurityException ignored) { }
                        }
                        if (name == null || name.isEmpty()) name = "Unnamed BLE device";
                        listener.onScan(device.getAddress(), name, result.getRssi());
                    } catch (SecurityException ex) {
                        error("Nearby Devices permission was revoked during scanning: " + ex.getMessage());
                        finishScan();
                    } catch (RuntimeException ex) {
                        error("Could not process a nearby Bluetooth result: " + ex.getMessage());
                        finishScan();
                    }
                }
                @Override public void onScanFailed(int errorCode) {
                    error("Android BLE scan failed (code " + errorCode + "). Check Nearby Devices permission and Bluetooth state.");
                    finishScan();
                }
            };
            scanner.startScan(scanCallback);
            handler.removeCallbacks(finishRunnable);
            handler.postDelayed(finishRunnable, Math.max(3, seconds) * 1000L);
        } catch (SecurityException ex) {
            error("Nearby Devices permission is missing. Allow Nearby Devices for Ciao Tracker and try again: " + ex.getMessage());
            finishScan();
        } catch (RuntimeException ex) {
            error("Could not start Bluetooth scan: " + ex.getMessage());
            finishScan();
        }
    }

    private final Runnable finishRunnable = new Runnable() {
        @Override public void run() { finishScan(); }
    };

    private void finishScan() {
        stopScanInternal();
        if (listener != null) {
            try { listener.onScanFinished(); } catch (Exception ignored) { }
        }
    }

    private void stopScanInternal() {
        handler.removeCallbacks(finishRunnable);
        try {
            if (scanner != null && scanCallback != null) scanner.stopScan(scanCallback);
        } catch (Exception ignored) { }
        scanCallback = null;
    }

    public void stopScan() { stopScanInternal(); }

    public void connect(String address, EventListener eventListener) {
        connect(address, eventListener, false);
    }

    /** Use Android background auto-connect mode for retries after first contact. */
    public void connect(String address, EventListener eventListener, boolean autoConnect) {
        this.listener = eventListener;
        try {
            // The service can be asked to restore saved trackers on app launch
            // while a previous GATT session is already active. Do not open a
            // duplicate BluetoothGatt for the same known address.
            if (address != null && gatts.containsKey(address)) return;
            BluetoothAdapter currentAdapter = getAdapterSafely();
            if (currentAdapter == null || !currentAdapter.isEnabled()) {
                connectFailed(address, "Bluetooth is unavailable or switched off. Reconnect will retry.");
                return;
            }
            BluetoothDevice device = currentAdapter.getRemoteDevice(address);
            BluetoothGattCallback callback = new BluetoothGattCallback() {
                @Override public void onConnectionStateChange(BluetoothGatt gatt, int status, int newState) {
                    String mac = gatt.getDevice().getAddress();
                    if (newState == BluetoothProfile.STATE_CONNECTED) {
                        if (listener != null) listener.onConnected(mac);
                        boolean started = gatt.discoverServices();
                        if (!started) error("Android could not start GATT service discovery for " + mac);
                    } else if (newState == BluetoothProfile.STATE_DISCONNECTED) {
                        gatts.remove(mac);
                        ringingAddresses.remove(mac);
                        operationQueues.remove(mac);
                        operationBusy.remove(mac);
                        if (listener != null) listener.onDisconnected(mac, status);
                        try { gatt.close(); } catch (Exception ignored) { }
                    }
                }

                @Override public void onServicesDiscovered(BluetoothGatt gatt, int status) {
                    if (status != BluetoothGatt.GATT_SUCCESS) {
                        error("GATT service discovery failed (status " + status + ").");
                        return;
                    }
                    StringBuilder output = new StringBuilder();
                    for (BluetoothGattService service : gatt.getServices()) {
                        for (BluetoothGattCharacteristic characteristic : service.getCharacteristics()) {
                            if (output.length() > 0) output.append("\n");
                            output.append(service.getUuid().toString()).append("|")
                                  .append(characteristic.getUuid().toString()).append("|")
                                  .append(characteristic.getProperties());
                        }
                    }
                    if (listener != null) listener.onServices(gatt.getDevice().getAddress(), output.toString());
                    queueInitialGattReadsAndNotifications(gatt);
                }

                @Override public void onCharacteristicRead(BluetoothGatt gatt,
                        BluetoothGattCharacteristic characteristic, int status) {
                    emitCharacteristic(gatt, characteristic, "read", status);
                    finishOperation(gatt);
                }

                @Override public void onCharacteristicRead(BluetoothGatt gatt,
                        BluetoothGattCharacteristic characteristic, byte[] value, int status) {
                    emitCharacteristicBytes(gatt, characteristic, value, "read", status);
                    finishOperation(gatt);
                }

                @Override public void onCharacteristicChanged(BluetoothGatt gatt,
                        BluetoothGattCharacteristic characteristic) {
                    emitCharacteristic(gatt, characteristic, "notify", 0);
                }

                @Override public void onCharacteristicChanged(BluetoothGatt gatt,
                        BluetoothGattCharacteristic characteristic, byte[] value) {
                    emitCharacteristicBytes(gatt, characteristic, value, "notify", 0);
                }

                @Override public void onDescriptorWrite(BluetoothGatt gatt,
                        BluetoothGattDescriptor descriptor, int status) {
                    if (status != BluetoothGatt.GATT_SUCCESS) {
                        error("Notification descriptor write failed (status " + status + ").");
                    }
                    finishOperation(gatt);
                }

                @Override public void onCharacteristicWrite(BluetoothGatt gatt,
                        BluetoothGattCharacteristic characteristic, int status) {
                    if (status != BluetoothGatt.GATT_SUCCESS) {
                        if (ALERT_LEVEL.equals(characteristic.getUuid())) {
                            String address = gatt.getDevice().getAddress();
                            ringingAddresses.remove(address);
                            ringFailed(address, "Tracker alert write failed (status " + status + ").");
                        } else {
                            error("Characteristic write failed (status " + status + ").");
                        }
                    }
                    finishOperation(gatt);
                }
            };
            BluetoothGatt gatt;
            if (Build.VERSION.SDK_INT >= 23) {
                gatt = device.connectGatt(context, autoConnect, callback, BluetoothDevice.TRANSPORT_LE);
            } else {
                gatt = device.connectGatt(context, autoConnect, callback);
            }
            if (gatt != null) gatts.put(address, gatt);
            else connectFailed(address, "Android could not create a GATT connection.");
        } catch (SecurityException ex) {
            connectFailed(address, "Bluetooth permission is missing: " + ex.getMessage());
        } catch (Exception ex) {
            connectFailed(address, "Could not connect to " + address + ": " + ex.getMessage());
        }
    }

    private void connectFailed(String address, String message) {
        EventListener active = listener;
        if (active != null) {
            try { active.onConnectFailed(address, message); } catch (Exception ignored) { }
        } else {
            error(message);
        }
    }

    /** Close a direct GATT attempt that did not reach the connected state. */
    public void cancelConnection(String address) {
        if (address == null) return;
        BluetoothGatt gatt = gatts.remove(address);
        operationQueues.remove(address);
        operationBusy.remove(address);
        if (gatt != null) {
            try { gatt.disconnect(); } catch (Exception ignored) { }
            try { gatt.close(); } catch (Exception ignored) { }
        }
    }

    private void queueInitialGattReadsAndNotifications(BluetoothGatt gatt) {
        for (BluetoothGattService service : gatt.getServices()) {
            for (BluetoothGattCharacteristic characteristic : service.getCharacteristics()) {
                int properties = characteristic.getProperties();
                if ((properties & BluetoothGattCharacteristic.PROPERTY_READ) != 0) {
                    enqueue(gatt, () -> {
                        try {
                            if (!gatt.readCharacteristic(characteristic)) finishOperation(gatt);
                        } catch (SecurityException ex) {
                            error("Read permission missing: " + ex.getMessage());
                            finishOperation(gatt);
                        }
                    });
                }
                if (NOTIFY_UUIDS.contains(characteristic.getUuid()) &&
                        ((properties & BluetoothGattCharacteristic.PROPERTY_NOTIFY) != 0 ||
                         (properties & BluetoothGattCharacteristic.PROPERTY_INDICATE) != 0)) {
                    enqueue(gatt, () -> enableNotificationNow(gatt, characteristic));
                }
            }
        }
        runNext(gatt);
    }

    private void enableNotificationNow(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic) {
        try {
            if (!gatt.setCharacteristicNotification(characteristic, true)) {
                error("Could not enable notifications for " + characteristic.getUuid());
                finishOperation(gatt);
                return;
            }
            BluetoothGattDescriptor descriptor = characteristic.getDescriptor(CCCD);
            if (descriptor == null) {
                error("CCCD descriptor missing for " + characteristic.getUuid());
                finishOperation(gatt);
                return;
            }
            byte[] value = (characteristic.getProperties() & BluetoothGattCharacteristic.PROPERTY_NOTIFY) != 0
                    ? BluetoothGattDescriptor.ENABLE_NOTIFICATION_VALUE
                    : BluetoothGattDescriptor.ENABLE_INDICATION_VALUE;
            descriptor.setValue(value);
            if (!gatt.writeDescriptor(descriptor)) finishOperation(gatt);
        } catch (SecurityException ex) {
            error("Notification permission missing: " + ex.getMessage());
            finishOperation(gatt);
        }
    }

    private void enqueue(BluetoothGatt gatt, Runnable operation) {
        String address = gatt.getDevice().getAddress();
        Queue<Runnable> queue = operationQueues.get(address);
        if (queue == null) {
            queue = new ArrayDeque<>();
            operationQueues.put(address, queue);
        }
        queue.add(operation);
    }

    private void runNext(BluetoothGatt gatt) {
        String address = gatt.getDevice().getAddress();
        if (operationBusy.contains(address)) return;
        Queue<Runnable> queue = operationQueues.get(address);
        if (queue == null || queue.isEmpty()) return;
        Runnable next = queue.poll();
        operationBusy.add(address);
        try { next.run(); }
        catch (Exception ex) {
            error("GATT operation failed: " + ex.getMessage());
            finishOperation(gatt);
        }
    }

    private void finishOperation(BluetoothGatt gatt) {
        operationBusy.remove(gatt.getDevice().getAddress());
        runNext(gatt);
    }

    private void emitCharacteristic(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic,
                                    String operation, int status) {
        byte[] value = characteristic.getValue();
        emitCharacteristicBytes(gatt, characteristic, value, operation, status);
    }

    private void emitCharacteristicBytes(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic,
                                         byte[] value, String operation, int status) {
        if (listener != null) {
            String serviceUuid = null;
            try {
                BluetoothGattService parent = characteristic.getService();
                if (parent != null) serviceUuid = parent.getUuid().toString();
            } catch (Exception ignored) { }
            try { listener.onCharacteristic(gatt.getDevice().getAddress(), serviceUuid,
                    characteristic.getUuid().toString(),
                    value == null ? new byte[0] : value.clone(), operation, status); }
            catch (Exception ignored) { }
        }
    }

    public void readCharacteristic(String address, String uuidText) {
        readCharacteristic(address, null, uuidText);
    }

    /** Read a characteristic under a specific service when UUIDs are reused. */
    public void readCharacteristic(String address, String serviceUuidText, String uuidText) {
        BluetoothGatt gatt = gatts.get(address);
        if (gatt == null) { error("No active GATT connection for " + address); return; }
        try {
            UUID uuid = UUID.fromString(uuidText);
            BluetoothGattCharacteristic characteristic;
            if (serviceUuidText == null || serviceUuidText.isEmpty()) {
                characteristic = findCharacteristic(gatt, uuid);
            } else {
                BluetoothGattService service = gatt.getService(UUID.fromString(serviceUuidText));
                characteristic = service == null ? null : service.getCharacteristic(uuid);
            }
            if (characteristic == null) {
                error("Characteristic not found: " + uuidText +
                        (serviceUuidText == null ? "" : " under " + serviceUuidText));
                return;
            }
            enqueue(gatt, () -> {
                try { if (!gatt.readCharacteristic(characteristic)) finishOperation(gatt); }
                catch (SecurityException ex) { error("Bluetooth permission missing: " + ex.getMessage()); finishOperation(gatt); }
            });
            runNext(gatt);
        } catch (Exception ex) { error("Read request failed: " + ex.getMessage()); }
    }

    public void enableNotifications(String address, String uuidText) {
        BluetoothGatt gatt = gatts.get(address);
        if (gatt == null) { error("No active GATT connection for " + address); return; }
        try {
            BluetoothGattCharacteristic characteristic = findCharacteristic(gatt, UUID.fromString(uuidText));
            if (characteristic == null) { error("Characteristic not found: " + uuidText); return; }
            enqueue(gatt, () -> enableNotificationNow(gatt, characteristic));
            runNext(gatt);
        } catch (Exception ex) { error("Notification setup failed: " + ex.getMessage()); }
    }

    private BluetoothGattCharacteristic findCharacteristic(BluetoothGatt gatt, UUID uuid) {
        for (BluetoothGattService service : gatt.getServices()) {
            BluetoothGattCharacteristic characteristic = service.getCharacteristic(uuid);
            if (characteristic != null) return characteristic;
        }
        return null;
    }

    /** Start Immediate Alert level 2 and leave it active until stopRingTracker(). */
    public void ringTracker(String address) {
        if (address == null || !ringingAddresses.add(address)) return;
        BluetoothGatt gatt = gatts.get(address);
        BluetoothGattCharacteristic characteristic = alertCharacteristic(gatt, address);
        if (characteristic == null) {
            ringingAddresses.remove(address);
            return;
        }
        enqueueAlertWrite(gatt, characteristic, (byte) 0x02, "started");
    }

    /** Send Immediate Alert level 0 to cancel this tracker's alert. */
    public void stopRingTracker(String address) {
        if (address == null) return;
        ringingAddresses.remove(address);
        BluetoothGatt gatt = gatts.get(address);
        BluetoothGattCharacteristic characteristic = alertCharacteristic(gatt, address);
        if (characteristic == null) return;
        enqueueAlertWrite(gatt, characteristic, (byte) 0x00, "stopped");
    }

    private BluetoothGattCharacteristic alertCharacteristic(BluetoothGatt gatt, String address) {
        if (gatt == null) {
            ringFailed(address, "No active GATT connection for " + address);
            return null;
        }
        BluetoothGattService service = gatt.getService(IMMEDIATE_ALERT_SERVICE);
        BluetoothGattCharacteristic characteristic = service == null
                ? null : service.getCharacteristic(ALERT_LEVEL);
        if (characteristic == null) {
            ringFailed(address, "Standard Immediate Alert 1802/2A06 is not available on this tracker.");
        }
        return characteristic;
    }

    private void ringFailed(String address, String message) {
        EventListener active = listener;
        if (active != null) {
            try { active.onRingFailed(address, message); } catch (Exception ignored) { }
        } else {
            error(message);
        }
    }

    private void enqueueAlertWrite(BluetoothGatt gatt, BluetoothGattCharacteristic characteristic,
                                   byte level, String state) {
        enqueue(gatt, () -> {
            try {
                characteristic.setWriteType(BluetoothGattCharacteristic.WRITE_TYPE_DEFAULT);
                characteristic.setValue(new byte[]{level});
                if (!gatt.writeCharacteristic(characteristic)) {
                    error("Android rejected standard Immediate Alert write.");
                    finishOperation(gatt);
                    return;
                }
                if (listener != null) listener.onRing(gatt.getDevice().getAddress(), state);
            } catch (SecurityException ex) {
                error("Bluetooth permission missing: " + ex.getMessage());
                finishOperation(gatt);
            }
        });
        runNext(gatt);
    }

    public void disconnect(String address) {
        BluetoothGatt gatt = gatts.get(address);
        if (gatt == null) return;
        if (ringingAddresses.contains(address)) {
            // Queue level-zero alert before disconnecting; the GATT operation
            // queue waits for the write callback before closing this connection.
            stopRingTracker(address);
            enqueue(gatt, () -> {
                try { gatt.disconnect(); }
                catch (Exception ex) { error("Disconnect failed: " + ex.getMessage()); }
                finishOperation(gatt);
            });
            runNext(gatt);
            return;
        }
        try { gatt.disconnect(); }
        catch (Exception ex) { error("Disconnect failed: " + ex.getMessage()); }
    }

    public void disconnectAll() {
        for (String address : new ArrayList<>(gatts.keySet())) disconnect(address);
        stopScanInternal();
    }

    private void error(String message) {
        if (listener != null) {
            try { listener.onError(message); } catch (Exception ignored) { }
        }
    }
}
