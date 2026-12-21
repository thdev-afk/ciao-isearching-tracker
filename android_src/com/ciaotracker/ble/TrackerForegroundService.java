package com.ciaotracker.ble;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.bluetooth.BluetoothGattCharacteristic;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.media.RingtoneManager;
import android.net.Uri;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.content.pm.ServiceInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentLinkedQueue;

/**
 * Owns the Android BLE GATT connections independently of the Kivy Activity.
 * A connectedDevice foreground service is used while at least one tracker is
 * selected for monitoring. The Python UI polls the event queue when visible;
 * Find My Phone sound/vibration/notification are handled here even while the
 * Activity is paused or not visible.
 */
public final class TrackerForegroundService extends Service {
    private static final String PREFS = "ciao_tracker_background";
    private static final String KEY_DESIRED = "desired_addresses";
    private static final String CHANNEL_MONITOR = "ciao_tracker_monitor";
    private static final String CHANNEL_ALARM = "ciao_tracker_phone_alarm";
    private static final String CHANNEL_BATTERY = "ciao_tracker_low_battery";
    private static final String CHANNEL_CONNECTIONS = "ciao_tracker_connection_events";
    private static final int NOTIFICATION_MONITOR = 4310;
    private static final int NOTIFICATION_ALARM = 4311;
    private static final int NOTIFICATION_CONNECTION_BASE = 4400;
    private static final long CONNECT_TIMEOUT_MS = 25000L;
    private static final long MAX_RECONNECT_DELAY_MS = 120000L;

    private static final String ACTION_SCAN = "com.ciaotracker.action.SCAN";
    private static final String ACTION_SCAN_STOP = "com.ciaotracker.action.SCAN_STOP";
    private static final String ACTION_CONNECT = "com.ciaotracker.action.CONNECT";
    private static final String ACTION_DISCONNECT = "com.ciaotracker.action.DISCONNECT";
    private static final String ACTION_DISCONNECT_ALL = "com.ciaotracker.action.DISCONNECT_ALL";
    private static final String ACTION_RING = "com.ciaotracker.action.RING";
    private static final String ACTION_STOP_RING = "com.ciaotracker.action.STOP_RING";
    private static final String ACTION_STOP_ALARM = "com.ciaotracker.action.STOP_ALARM";
    private static final String ACTION_ATTACH = "com.ciaotracker.action.ATTACH";
    private static final String ACTION_SET_FIND_ENABLED = "com.ciaotracker.action.SET_FIND_ENABLED";
    private static final String ACTION_SET_BATTERY_ALERTS = "com.ciaotracker.action.SET_BATTERY_ALERTS";
    private static final String ACTION_SET_TRACKER_NAME = "com.ciaotracker.action.SET_TRACKER_NAME";

    private static final ConcurrentLinkedQueue<String> EVENTS = new ConcurrentLinkedQueue<>();
    private static final String UUID_BATTERY_SERVICE = "0000180f-0000-1000-8000-00805f9b34fb";
    private static final String UUID_BATTERY = "00002a19-0000-1000-8000-00805f9b34fb";
    private static final String UUID_SINGLE = "0000ffe1-0000-1000-8000-00805f9b34fb";
    // There is no separate double-click characteristic. Two FFE1 events inside
    // this window are interpreted as a double press by the app/service.
    private static final long DOUBLE_PRESS_WINDOW_MS = 450L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Set<String> desiredAddresses = new HashSet<>();
    private final Set<String> connectedAddresses = new HashSet<>();
    private final Set<String> connectingAddresses = new HashSet<>();
    private final Set<String> reconnectScheduledAddresses = new HashSet<>();
    private final Map<String, Integer> reconnectAttempts = new HashMap<>();
    private final Map<String, Runnable> reconnectCallbacks = new HashMap<>();
    private final Map<String, Runnable> connectionTimeouts = new HashMap<>();
    private final Map<String, String> trackerNames = new HashMap<>();
    private final Map<String, PendingButtonPress> pendingButtonPresses = new HashMap<>();

    private BluetoothBridge bridge;
    private MediaPlayer alarmPlayer;
    private Vibrator vibrator;
    private boolean phoneAlarmActive = false;
    private boolean findPhoneEnabled = true;
    private boolean batteryAlertsEnabled = true;
    private int batteryThreshold = 20;
    private String phoneAlarmAddress = "";
    private final Runnable batteryPollRunnable = new Runnable() {
        @Override public void run() {
            if (bridge != null) {
                for (String address : new HashSet<>(connectedAddresses)) {
                    try { bridge.readCharacteristic(address, UUID_BATTERY_SERVICE, UUID_BATTERY); }
                    catch (Exception ignored) { }
                }
            }
            if (!desiredAddresses.isEmpty()) handler.postDelayed(this, 30L * 60L * 1000L);
        }
    };

    /** Called from Pyjnius. Starts the service from the foreground UI action. */
    public static void command(Context context, String action, String address, int value) {
        Intent intent = new Intent(context, TrackerForegroundService.class);
        intent.setAction(action);
        intent.putExtra("address", address == null ? "" : address);
        intent.putExtra("value", value);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
                    (ACTION_CONNECT.equals(action) || ACTION_RING.equals(action))) {
                context.startForegroundService(intent);
            } else {
                context.startService(intent);
            }
        } catch (Exception ex) {
            JSONObject e = event("error"); put(e, "message", "Could not start Bluetooth background service: " + ex.getMessage()); enqueueEvent(e);
        }
    }

    /** Store a saved display name for background connection notifications. */
    public static void setTrackerName(Context context, String address, String name) {
        Intent intent = new Intent(context, TrackerForegroundService.class);
        intent.setAction(ACTION_SET_TRACKER_NAME);
        intent.putExtra("address", address == null ? "" : address);
        intent.putExtra("name", name == null ? "" : name);
        try {
            context.startService(intent);
        } catch (Exception ex) {
            JSONObject e = event("error");
            put(e, "message", "Could not store tracker notification name: " + ex.getMessage());
            enqueueEvent(e);
        }
    }

    /** Drain queued callbacks into one JSON array for the Python/Kivy UI. */
    public static String drainEventsJson() {
        JSONArray array = new JSONArray();
        String item;
        while ((item = EVENTS.poll()) != null) {
            try { array.put(new JSONObject(item)); }
            catch (Exception ignored) { }
        }
        return array.toString();
    }

    private static JSONObject event(String type) {
        JSONObject object = new JSONObject();
        try { object.put("type", type); } catch (Exception ignored) { }
        return object;
    }

    private static void enqueueEvent(JSONObject object) {
        if (object != null) {
            if (EVENTS.size() > 500) EVENTS.poll();
            EVENTS.offer(object.toString());
        }
    }

    private static JSONObject put(JSONObject object, String key, Object value) {
        try { object.put(key, value == null ? JSONObject.NULL : value); }
        catch (Exception ignored) { }
        return object;
    }

    private static String hex(byte[] value) {
        if (value == null || value.length == 0) return "";
        StringBuilder out = new StringBuilder();
        for (byte b : value) {
            if (out.length() > 0) out.append(' ');
            out.append(String.format(java.util.Locale.US, "%02X", b & 0xff));
        }
        return out.toString();
    }

    @Override public void onCreate() {
        super.onCreate();
        createNotificationChannels();
        vibrator = (Vibrator) getSystemService(VIBRATOR_SERVICE);
        SharedPreferences preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        Set<String> saved = preferences.getStringSet(KEY_DESIRED, new HashSet<String>());
        if (saved != null) desiredAddresses.addAll(saved);
        for (Map.Entry<String, ?> entry : preferences.getAll().entrySet()) {
            String key = entry.getKey();
            Object value = entry.getValue();
            if (key != null && key.startsWith("tracker_name_") && value instanceof String) {
                String address = key.substring("tracker_name_".length());
                String name = ((String) value).trim();
                if (!address.isEmpty() && !name.isEmpty()) trackerNames.put(address, name);
            }
        }
        findPhoneEnabled = preferences.getBoolean("find_phone_enabled", true);
        batteryAlertsEnabled = preferences.getBoolean("battery_alerts_enabled", true);
        batteryThreshold = preferences.getInt("battery_threshold", 20);
        try {
            bridge = new BluetoothBridge(this);
        } catch (RuntimeException ex) {
            // A service initialization problem must be reported to the app,
            // not crash the entire Android process.
            JSONObject e = event("error");
            put(e, "message", "Bluetooth service initialization failed: " + ex.getMessage());
            enqueueEvent(e);
            bridge = null;
        }
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? null : intent.getAction();
        if (action == null) {
            if (desiredAddresses.isEmpty()) {
                stopSelf();
                return START_NOT_STICKY;
            }
            ensureForeground("Restoring tracker connections…");
            reconnectDesiredAddresses();
            return START_STICKY;
        }

        String address = intent.getStringExtra("address");
        if (address == null) address = "";
        int value = intent.getIntExtra("value", 10);

        if (ACTION_ATTACH.equals(action)) {
            if (!desiredAddresses.isEmpty()) {
                ensureForeground("Monitoring " + desiredAddresses.size() + " saved tracker(s)");
                for (String connected : new HashSet<>(connectedAddresses)) {
                    JSONObject e = event("connected"); put(e, "address", connected); enqueueEvent(e);
                }
                reconnectDesiredAddresses();
                scheduleBatteryPoll();
            } else {
                stopSelf();
            }
        } else if (ACTION_SET_TRACKER_NAME.equals(action)) {
            String name = intent.getStringExtra("name");
            if (!address.isEmpty() && name != null && !name.trim().isEmpty()) {
                trackerNames.put(address, name.trim());
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                        .putString("tracker_name_" + address, name.trim()).apply();
            }
            if (desiredAddresses.isEmpty() && connectedAddresses.isEmpty()) stopSelf();
        } else if (ACTION_SET_FIND_ENABLED.equals(action)) {
            findPhoneEnabled = value != 0;
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("find_phone_enabled", findPhoneEnabled).apply();
            if (!findPhoneEnabled) stopPhoneAlarm(true);
            stopIfNoDesiredTrackers();
        } else if (ACTION_SET_BATTERY_ALERTS.equals(action)) {
            batteryAlertsEnabled = value >= 1000;
            batteryThreshold = Math.max(1, Math.min(50, value % 1000));
            getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putBoolean("battery_alerts_enabled", batteryAlertsEnabled)
                    .putInt("battery_threshold", batteryThreshold).apply();
            stopIfNoDesiredTrackers();
        } else if (ACTION_SCAN.equals(action)) {
            if (bridge == null) {
                bleListener.onError("Bluetooth service is not available. Close and reopen Ciao Tracker, then try again.");
            } else {
                try {
                    bridge.startScan(bleListener, Math.max(3, Math.min(30, value)));
                } catch (RuntimeException ex) {
                    bleListener.onError("Nearby scan failed safely: " + ex.getMessage());
                }
            }
        } else if (ACTION_SCAN_STOP.equals(action)) {
            try {
                if (bridge != null) bridge.stopScan();
            } catch (RuntimeException ex) {
                bleListener.onError("Could not stop nearby scan: " + ex.getMessage());
            }
            stopIfNoDesiredTrackers();
        } else if (ACTION_CONNECT.equals(action)) {
            if (address.isEmpty()) return START_NOT_STICKY;
            desiredAddresses.add(address);
            persistDesiredAddresses();
            ensureForeground("Connecting to tracker…");
            beginConnection(address, false);
        } else if (ACTION_DISCONNECT.equals(action)) {
            desiredAddresses.remove(address);
            persistDesiredAddresses();
            reconnectAttempts.remove(address);
            cancelReconnect(address);
            cancelConnectionTimeout(address);
            connectingAddresses.remove(address);
            if (bridge != null) bridge.disconnect(address);
            updateMonitorNotification("Disconnecting tracker…");
            stopIfNoDesiredTrackers();
        } else if (ACTION_DISCONNECT_ALL.equals(action)) {
            desiredAddresses.clear();
            connectedAddresses.clear();
            persistDesiredAddresses();
            reconnectAttempts.clear();
            for (String pending : new HashSet<>(reconnectCallbacks.keySet())) cancelReconnect(pending);
            for (String pending : new HashSet<>(connectionTimeouts.keySet())) cancelConnectionTimeout(pending);
            connectingAddresses.clear();
            stopPhoneAlarm(false);
            if (bridge != null) bridge.disconnectAll();
            stopForegroundCompat();
            stopSelf();
        } else if (ACTION_RING.equals(action)) {
            if (!desiredAddresses.isEmpty()) ensureForeground("Sending tracker alert…");
            if (bridge != null && !address.isEmpty()) bridge.ringTracker(address);
        } else if (ACTION_STOP_RING.equals(action)) {
            if (bridge != null && !address.isEmpty()) bridge.stopRingTracker(address);
        } else if (ACTION_STOP_ALARM.equals(action)) {
            stopPhoneAlarm(true);
            stopIfNoDesiredTrackers();
        }
        return START_STICKY;
    }

    private final BluetoothBridge.EventListener bleListener = new BluetoothBridge.EventListener() {
        @Override public void onScan(String address, String name, int rssi) {
            JSONObject e = event("scan_device");
            put(e, "address", address); put(e, "name", name); put(e, "rssi", rssi);
            put(e, "service_uuids", new JSONArray()); enqueueEvent(e);
        }

        @Override public void onScanFinished() {
            enqueueEvent(event("scan_finished"));
            if (desiredAddresses.isEmpty()) handler.postDelayed(() -> {
                if (desiredAddresses.isEmpty() && connectedAddresses.isEmpty()) stopSelf();
            }, 700);
        }

        @Override public void onConnected(String address) {
            handler.post(() -> {
                cancelConnectionTimeout(address);
                cancelReconnect(address);
                connectingAddresses.remove(address);
                boolean newlyConnected = connectedAddresses.add(address);
                reconnectAttempts.remove(address);
                updateMonitorNotification("Monitoring " + connectedAddresses.size() + " tracker(s)");
                scheduleBatteryPoll();
                JSONObject e = event("connected"); put(e, "address", address); enqueueEvent(e);
                if (newlyConnected && desiredAddresses.contains(address)) postConnectionNotification(address, true);
            });
        }

        @Override public void onDisconnected(String address, int status) {
            handler.post(() -> {
                flushPendingButtonPress(address);
                boolean wasConnected = connectedAddresses.remove(address);
                connectingAddresses.remove(address);
                cancelConnectionTimeout(address);
                JSONObject e = event("disconnected");
                put(e, "address", address);
                put(e, "status", status);
                enqueueEvent(e);
                // A deliberate disconnect removes the address from desiredAddresses first.
                if (wasConnected && desiredAddresses.contains(address)) postConnectionNotification(address, false);
                if (desiredAddresses.contains(address)) scheduleReconnect(address);
                else stopIfNoDesiredTrackers();
            });
        }

        @Override public void onConnectFailed(String address, String message) {
            handler.post(() -> {
                cancelConnectionTimeout(address);
                connectingAddresses.remove(address);
                JSONObject e = event("connect_error");
                put(e, "address", address);
                put(e, "message", message);
                enqueueEvent(e);
                if (desiredAddresses.contains(address)) scheduleReconnect(address);
                else stopIfNoDesiredTrackers();
            });
        }

        @Override public void onServices(String address, String servicesText) {
            JSONObject e = event("services"); put(e, "address", address); put(e, "services_text", servicesText); enqueueEvent(e);
        }

        @Override public void onCharacteristic(String address, String serviceUuid, String uuid,
                                               byte[] value, String operation, int status) {
            byte[] bytes = value == null ? new byte[0] : value.clone();
            String normalized = uuid == null ? "" : uuid.toLowerCase(java.util.Locale.US);
            String normalizedService = serviceUuid == null ? "" : serviceUuid.toLowerCase(java.util.Locale.US);
            boolean isBatteryCharacteristic = UUID_BATTERY.equals(normalized)
                    && UUID_BATTERY_SERVICE.equals(normalizedService);
            boolean isNotify = "notify".equals(operation);
            JSONObject e = event(isNotify ? "notification" : "characteristic");
            put(e, "address", address); put(e, "uuid", normalized); put(e, "value_hex", hex(bytes));
            put(e, "operation", operation); put(e, "status", status);
            put(e, "service_uuid", normalizedService.isEmpty() ? knownService(normalized) : normalizedService);
            enqueueEvent(e);

            // 2A19 is always handled as standard Battery Level when it belongs to
            // service 180F. Battery notifications never enter button detection.
            if (isBatteryCharacteristic && bytes.length == 1 && (bytes[0] & 0xff) <= 100
                    && (isNotify || "read".equals(operation))) {
                processBatteryAlert(address, bytes[0] & 0xff);
            }

            // This tracker uses a single button-notification stream (FFE1).
            // The service infers a double press from two notifications in time;
            // no second UUID or vendor-specific write is assumed.
            if (isNotify && UUID_SINGLE.equals(normalized)) {
                queueButtonPress(address, normalized, normalizedService, bytes);
            }
        }

        @Override public void onRing(String address, String state) {
            JSONObject e = event("started".equals(state) ? "ring_started" : "ring_stopped");
            put(e, "address", address);
            put(e, "method", "Android standard 1802/2A06");
            enqueueEvent(e);
        }

        @Override public void onRingFailed(String address, String message) {
            JSONObject e = event("ring_error");
            put(e, "address", address);
            put(e, "message", message);
            enqueueEvent(e);
        }

        @Override public void onError(String message) {
            JSONObject e = event("error"); put(e, "message", message); enqueueEvent(e);
        }
    };

    private static final class PendingButtonPress {
        final long receivedAtMs;
        final String uuid;
        final String serviceUuid;
        final byte[] payload;
        Runnable timeout;

        PendingButtonPress(String uuid, String serviceUuid, byte[] payload) {
            this.receivedAtMs = SystemClock.elapsedRealtime();
            this.uuid = uuid;
            this.serviceUuid = serviceUuid;
            this.payload = payload == null ? new byte[0] : payload.clone();
        }
    }

    private void queueButtonPress(String address, String uuid, String serviceUuid, byte[] payload) {
        handler.post(() -> {
            long now = SystemClock.elapsedRealtime();
            PendingButtonPress previous = pendingButtonPresses.get(address);
            if (previous != null && now - previous.receivedAtMs <= DOUBLE_PRESS_WINDOW_MS) {
                handler.removeCallbacks(previous.timeout);
                pendingButtonPresses.remove(address);
                emitButtonSignal(address, "double", uuid, serviceUuid, payload);
                return;
            }

            // If the main handler was delayed past the window, resolve the older
            // press as a single before storing this new one.
            if (previous != null) {
                handler.removeCallbacks(previous.timeout);
                pendingButtonPresses.remove(address);
                emitButtonSignal(address, "single", previous.uuid,
                        previous.serviceUuid, previous.payload);
            }

            PendingButtonPress current = new PendingButtonPress(uuid, serviceUuid, payload);
            current.timeout = () -> {
                if (pendingButtonPresses.get(address) == current) {
                    pendingButtonPresses.remove(address);
                    emitButtonSignal(address, "single", current.uuid,
                            current.serviceUuid, current.payload);
                }
            };
            pendingButtonPresses.put(address, current);
            handler.postDelayed(current.timeout, DOUBLE_PRESS_WINDOW_MS);
        });
    }

    private void flushPendingButtonPress(String address) {
        handler.post(() -> {
            PendingButtonPress pending = pendingButtonPresses.remove(address);
            if (pending == null) return;
            handler.removeCallbacks(pending.timeout);
            emitButtonSignal(address, "single", pending.uuid, pending.serviceUuid, pending.payload);
        });
    }

    private void emitButtonSignal(String address, String action, String uuid,
                                  String serviceUuid, byte[] payload) {
        JSONObject e = event("button_signal");
        put(e, "address", address); put(e, "action", action); put(e, "uuid", uuid);
        put(e, "service_uuid", serviceUuid); put(e, "value_hex", hex(payload)); enqueueEvent(e);
        if ("double".equals(action) && findPhoneEnabled) startPhoneAlarm(address);
    }

    private String knownService(String characteristic) {
        if (characteristic.endsWith("2a19" + "-0000-1000-8000-00805f9b34fb")) return "0000180f-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("2a07" + "-0000-1000-8000-00805f9b34fb")) return "00001804-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("ffe1" + "-0000-1000-8000-00805f9b34fb")) return "0000ffe0-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("ff03" + "-0000-1000-8000-00805f9b34fb")) return "0000ff01-0000-1000-8000-00805f9b34fb";
        if (characteristic.endsWith("ae02" + "-0000-1000-8000-00805f9b34fb")) return "0000ae00-0000-1000-8000-00805f9b34fb";
        return null;
    }

    private void scheduleBatteryPoll() {
        handler.removeCallbacks(batteryPollRunnable);
        if (!desiredAddresses.isEmpty()) handler.postDelayed(batteryPollRunnable, 30L * 60L * 1000L);
    }

    private void beginConnection(String address, boolean autoConnect) {
        if (address == null || address.isEmpty() || !desiredAddresses.contains(address)
                || connectedAddresses.contains(address) || connectingAddresses.contains(address)
                || bridge == null) return;
        cancelReconnect(address);
        connectingAddresses.add(address);
        updateMonitorNotification(autoConnect
                ? "Waiting for " + trackerDisplayName(address) + " to return…"
                : "Connecting to " + trackerDisplayName(address) + "…");
        // Direct first attempts time out. Auto-connect retries wait for the
        // peripheral to return and do not need a repeating connection timer.
        if (!autoConnect) {
            Runnable timeout = () -> {
                connectionTimeouts.remove(address);
                if (desiredAddresses.contains(address) && connectingAddresses.remove(address)) {
                    if (bridge != null) bridge.cancelConnection(address);
                    JSONObject e = event("connect_timeout");
                    put(e, "address", address);
                    put(e, "message", "Connection attempt timed out; retrying.");
                    enqueueEvent(e);
                    scheduleReconnect(address);
                }
            };
            connectionTimeouts.put(address, timeout);
            handler.postDelayed(timeout, CONNECT_TIMEOUT_MS);
        }
        bridge.connect(address, bleListener, autoConnect);
    }

    private void cancelConnectionTimeout(String address) {
        Runnable timeout = connectionTimeouts.remove(address);
        if (timeout != null) handler.removeCallbacks(timeout);
    }

    private void cancelReconnect(String address) {
        Runnable retry = reconnectCallbacks.remove(address);
        if (retry != null) handler.removeCallbacks(retry);
        reconnectScheduledAddresses.remove(address);
    }

    private void scheduleReconnect(String address) {
        if (!desiredAddresses.contains(address) || connectedAddresses.contains(address)
                || reconnectScheduledAddresses.contains(address)) return;
        int attempt = reconnectAttempts.containsKey(address) ? reconnectAttempts.get(address) + 1 : 1;
        reconnectAttempts.put(address, attempt);
        long delay = Math.min(MAX_RECONNECT_DELAY_MS, 2000L * (1L << Math.min(6, attempt - 1)));
        updateMonitorNotification("Reconnecting to " + trackerDisplayName(address)
                + " (attempt " + attempt + ")");
        reconnectScheduledAddresses.add(address);
        Runnable retry = () -> {
            reconnectCallbacks.remove(address);
            reconnectScheduledAddresses.remove(address);
            if (desiredAddresses.contains(address) && !connectedAddresses.contains(address)) {
                beginConnection(address, true);
            }
        };
        reconnectCallbacks.put(address, retry);
        handler.postDelayed(retry, delay);
    }

    private void reconnectDesiredAddresses() {
        for (String address : new ArrayList<>(desiredAddresses)) beginConnection(address, true);
    }

    private String trackerDisplayName(String address) {
        String name = trackerNames.get(address);
        if (name != null && !name.trim().isEmpty()) return name.trim();
        if (address == null || address.isEmpty()) return "tracker";
        return "Tracker …" + address.substring(Math.max(0, address.length() - 5));
    }

    private void persistDesiredAddresses() {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putStringSet(KEY_DESIRED, new HashSet<>(desiredAddresses)).apply();
    }

    private void stopIfNoDesiredTrackers() {
        if (!desiredAddresses.isEmpty()) {
            updateMonitorNotification("Waiting for tracker signal…");
            return;
        }
        handler.postDelayed(() -> {
            if (desiredAddresses.isEmpty() && connectedAddresses.isEmpty()) {
                handler.removeCallbacks(batteryPollRunnable);
                stopForegroundCompat();
                stopSelf();
            }
        }, 900);
    }

    private void ensureForeground(String status) {
        Notification notification = buildMonitorNotification(status);
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(NOTIFICATION_MONITOR, notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE);
            } else {
                startForeground(NOTIFICATION_MONITOR, notification);
            }
        } catch (Exception ex) {
            JSONObject e = event("error"); put(e, "message", "Foreground Bluetooth service could not start: " + ex.getMessage()); enqueueEvent(e);
        }
    }

    private void updateMonitorNotification(String status) {
        if (desiredAddresses.isEmpty()) return;
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_MONITOR, buildMonitorNotification(status));
    }

    private void postConnectionNotification(String address, boolean connected) {
        try {
            NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (manager == null) return;
            String name = trackerDisplayName(address);
            String title = connected ? "Tracker connected" : "Tracker disconnected";
            String message = connected
                    ? name + " is connected and being monitored."
                    : name + " lost connection. Ciao Tracker will keep trying to reconnect.";
            Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
            int notificationId = NOTIFICATION_CONNECTION_BASE
                    + (address.hashCode() & 0x3fffffff);
            Notification.Builder builder = notificationBuilder(CHANNEL_CONNECTIONS)
                    .setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(title)
                    .setContentText(message)
                    .setCategory(Notification.CATEGORY_STATUS)
                    .setAutoCancel(true)
                    .setOnlyAlertOnce(false)
                    .setPriority(Notification.PRIORITY_DEFAULT);
            if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
                builder.setDefaults(Notification.DEFAULT_SOUND | Notification.DEFAULT_VIBRATE);
            }
            if (launch != null) {
                PendingIntent openApp = PendingIntent.getActivity(
                        this, notificationId, launch,
                        PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
                builder.setContentIntent(openApp);
            }
            manager.notify(notificationId, builder.build());
        } catch (SecurityException ex) {
            // Android 13+ may suppress alerts until POST_NOTIFICATIONS is granted.
        } catch (Exception ignored) { }
    }

    private Notification buildMonitorNotification(String status) {
        Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent openApp = launch == null ? null : PendingIntent.getActivity(
                this, 1, launch, PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Notification.Builder builder = notificationBuilder(CHANNEL_MONITOR)
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle("Ciao Tracker is monitoring")
                .setContentText(status)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setCategory(Notification.CATEGORY_SERVICE)
                .setPriority(Notification.PRIORITY_LOW);
        if (openApp != null) builder.setContentIntent(openApp);
        Intent stop = new Intent(this, TrackerForegroundService.class).setAction(ACTION_DISCONNECT_ALL);
        PendingIntent stopPending = PendingIntent.getService(this, 10, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        builder.addAction(android.R.drawable.ic_menu_close_clear_cancel,
                "STOP MONITORING", stopPending);
        return builder.build();
    }

    private void createNotificationChannels() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return;
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager == null) return;
        NotificationChannel monitor = new NotificationChannel(CHANNEL_MONITOR,
                "Bluetooth tracker monitoring", NotificationManager.IMPORTANCE_LOW);
        monitor.setDescription("Shows when Ciao Tracker is keeping a Bluetooth tracker connected.");
        monitor.setSound(null, null);
        manager.createNotificationChannel(monitor);
        NotificationChannel alarm = new NotificationChannel(CHANNEL_ALARM,
                "Find My Phone alert", NotificationManager.IMPORTANCE_HIGH);
        alarm.setDescription("Loud alert started by quickly pressing your Ciao tracker button twice.");
        alarm.enableVibration(true);
        alarm.setVibrationPattern(new long[]{0, 500, 250, 500, 250, 500});
        manager.createNotificationChannel(alarm);
        NotificationChannel battery = new NotificationChannel(CHANNEL_BATTERY,
                "Low tracker battery", NotificationManager.IMPORTANCE_DEFAULT);
        battery.setDescription("Warns when a connected Ciao tracker battery reaches your chosen level.");
        manager.createNotificationChannel(battery);
        NotificationChannel connections = new NotificationChannel(
                CHANNEL_CONNECTIONS, "Tracker connection alerts",
                NotificationManager.IMPORTANCE_DEFAULT
        );
        connections.setDescription("Alerts when a saved tracker connects or unexpectedly disconnects.");
        connections.enableVibration(true);
        manager.createNotificationChannel(connections);
    }

    private Notification.Builder notificationBuilder(String channel) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) return new Notification.Builder(this, channel);
        return new Notification.Builder(this);
    }

    private int immutableFlag() {
        return Build.VERSION.SDK_INT >= Build.VERSION_CODES.M ? PendingIntent.FLAG_IMMUTABLE : 0;
    }

    private void startPhoneAlarm(String address) {
        if (phoneAlarmActive) return;
        phoneAlarmActive = true;
        phoneAlarmAddress = address;
        try {
            Uri alarmUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_ALARM);
            if (alarmUri == null) alarmUri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION);
            if (alarmUri != null) {
                alarmPlayer = new MediaPlayer();
                alarmPlayer.setAudioAttributes(new AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_ALARM)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build());
                alarmPlayer.setDataSource(this, alarmUri);
                alarmPlayer.setLooping(true);
                alarmPlayer.setVolume(1.0f, 1.0f);
                alarmPlayer.prepare();
                alarmPlayer.start();
            }
        } catch (Exception ex) {
            if (alarmPlayer != null) { try { alarmPlayer.release(); } catch (Exception ignored) { } alarmPlayer = null; }
        }
        try {
            if (vibrator != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    vibrator.vibrate(VibrationEffect.createWaveform(new long[]{0, 550, 250, 550, 300}, 0));
                } else {
                    vibrator.vibrate(new long[]{0, 550, 250, 550, 300}, 0);
                }
            }
        } catch (Exception ignored) { }
        showPhoneAlarmNotification();
        JSONObject e = event("find_phone_started"); put(e, "address", address); enqueueEvent(e);
    }

    private void showPhoneAlarmNotification() {
        Intent stop = new Intent(this, TrackerForegroundService.class).setAction(ACTION_STOP_ALARM);
        PendingIntent stopPending = PendingIntent.getService(this, 2, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent openApp = launch == null ? null : PendingIntent.getActivity(
                this, 3, launch, PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Notification.Builder builder = notificationBuilder(CHANNEL_ALARM)
                .setSmallIcon(android.R.drawable.ic_dialog_alert)
                .setContentTitle("FIND MY PHONE")
                .setContentText("Your Ciao tracker is looking for this phone. Tap STOP when found.")
                .setOngoing(true)
                .setAutoCancel(false)
                .setCategory(Notification.CATEGORY_ALARM)
                .setPriority(Notification.PRIORITY_MAX)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "STOP ALERT", stopPending);
        if (openApp != null) builder.setContentIntent(openApp);
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_ALARM, builder.build());
    }

    private void stopPhoneAlarm(boolean emit) {
        boolean wasActive = phoneAlarmActive;
        phoneAlarmActive = false;
        phoneAlarmAddress = "";
        if (alarmPlayer != null) {
            try { if (alarmPlayer.isPlaying()) alarmPlayer.stop(); } catch (Exception ignored) { }
            try { alarmPlayer.release(); } catch (Exception ignored) { }
            alarmPlayer = null;
        }
        try { if (vibrator != null) vibrator.cancel(); } catch (Exception ignored) { }
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.cancel(NOTIFICATION_ALARM);
        if (emit && wasActive) enqueueEvent(event("find_phone_stopped"));
    }

    private void processBatteryAlert(String address, int level) {
        if (level >= Math.min(100, batteryThreshold + 5)) {
            getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("low_alerted_" + address, false).apply();
            return;
        }
        SharedPreferences preferences = getSharedPreferences(PREFS, MODE_PRIVATE);
        String key = "low_alerted_" + address;
        if (!batteryAlertsEnabled || level > batteryThreshold || preferences.getBoolean(key, false)) return;
        preferences.edit().putBoolean(key, true).apply();
        JSONObject e = event("low_battery_alert");
        put(e, "address", address); put(e, "battery", level); put(e, "threshold", batteryThreshold);
        enqueueEvent(e);
        showLowBatteryNotification(address, level);
    }

    private void showLowBatteryNotification(String address, int level) {
        Intent launch = getPackageManager().getLaunchIntentForPackage(getPackageName());
        PendingIntent openApp = launch == null ? null : PendingIntent.getActivity(
                this, 4, launch, PendingIntent.FLAG_UPDATE_CURRENT | immutableFlag());
        Notification.Builder builder = notificationBuilder(CHANNEL_BATTERY)
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle("Ciao Tracker battery low")
                .setContentText("Tracker " + address + " is at " + level + "%.")
                .setAutoCancel(true)
                .setPriority(Notification.PRIORITY_DEFAULT);
        if (openApp != null) builder.setContentIntent(openApp);
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (manager != null) manager.notify(NOTIFICATION_ALARM + 100 + Math.abs(address.hashCode() % 1000), builder.build());
    }

    private void stopForegroundCompat() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) stopForeground(STOP_FOREGROUND_REMOVE);
        else stopForeground(true);
    }

    @Override public void onTaskRemoved(Intent rootIntent) {
        // stopWithTask=false keeps this foreground service alive when the user
        // removes the Activity from Recents. Reassert foreground state and make
        // sure every saved tracker still has a reconnect path.
        if (!desiredAddresses.isEmpty()) {
            ensureForeground("Monitoring " + desiredAddresses.size() + " saved tracker(s) in background");
            reconnectDesiredAddresses();
            scheduleBatteryPoll();
        }
        super.onTaskRemoved(rootIntent);
    }

    @Override public void onDestroy() {
        stopPhoneAlarm(false);
        for (PendingButtonPress pending : pendingButtonPresses.values()) {
            if (pending.timeout != null) handler.removeCallbacks(pending.timeout);
        }
        pendingButtonPresses.clear();
        handler.removeCallbacks(batteryPollRunnable);
        if (bridge != null) {
            try { bridge.disconnectAll(); } catch (Exception ignored) { }
        }
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
