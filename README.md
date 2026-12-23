# Ciao iSearching Tracker — V1.12.2

## V1.12.2 map navigation and Find My Phone audio

- Map zoom has visible zoom-out and zoom-in controls, plus actions to center on this phone or fit all saved locations.
- A separate green phone marker shows the phone's current or last-known GPS position. Selecting a tracker name below the map centers on that tracker's latest sighting.
- Find My Phone temporarily raises the Android alarm stream to the device's maximum and restores the previous level when the alert is stopped. The alert continues looping until cancelled.

## V1.12.1 Android update installer reliability

- Before opening Android's installer, validate that the downloaded APK is a real APK for the installed Ciao Tracker package, has a higher version code, and has the same signing certificate.
- Use Android's package-install intent with a content-URI read grant. Check the per-app **Allow from this source** permission first and guide the user to the correct Android settings page when it is disabled.
- Keep the downloaded installer URI saved while settings are open; after returning to Ciao Tracker, the app rechecks permission and continues the installation.
- The CI build now compares the APK's actual signing certificate to the stable release keystore and checks package name/version metadata before publishing.

## V1.12.0 update notifications, feature ideas and service controls

- New-version notifications include **INSTALL** and **IGNORE VERSION** actions. Ignored versions are remembered, and installation still uses Android's confirmation screen.
- Feature suggestions open a prefilled GitHub issue. After you submit it, repository automation adds the idea and issue link to `ideas.txt`.
- Added settings for startup after device reboot, continuing monitoring after closing the app, connection notifications, fast/balanced reconnect, and battery polling interval.
- While monitoring saved trackers, the native service checks for app updates about every 12 hours and can show the same install/ignore notification without the app screen open.

## V1.11.0 Android-only app and persistent background monitoring

- Removed Windows launch scripts, desktop BLE backend, Windows camera setup, and desktop-only dependencies. The project now builds and runs as an Android app.
- The Android foreground service owns tracker GATT links independently of the Kivy screen. Closing the app or swiping it from Recents does not request a tracker disconnect; the service keeps reconnecting saved, unpaused trackers.
- On task removal, the service reasserts its foreground notification, restores reconnect scheduling, and continues battery polling.
- The ongoing monitoring notification includes **STOP MONITORING** for an intentional disconnect-all action. Closing the app and stopping monitoring are separate actions.
- The Activity detaches its UI event poller when closed; reopening reattaches to the same native service and existing tracker database.

## V1.10.2 continuous tracker ringing

- Ring Tag sends standard Immediate Alert level 2 and stays active until you press STOP RING. The app no longer sends an automatic stop after a few seconds.
- Each saved tracker has its own ring/stop state, so multiple tags can be controlled independently.
- STOP RING sends standard Immediate Alert level 0. A deliberate disconnect also attempts to send the stop command before closing the GATT connection.
- Android uses the standard explicit start/stop behavior; no vendor-specific BLE writes are added.


## V1.10.1 multi-tracker and map improvements

- The Map page now queries one latest GPS fix for every saved tag, rather than relying on a limited recent-sightings list. It includes an index row for every tracker, including tags that do not yet have a usable location.
- Marker labels are individually offset to help identify several tags that share the same recorded phone location. The actual pin coordinates are not modified.
- Connection-in-progress state is keyed case-insensitively per tracker to avoid duplicate starts caused by address casing differences.
- Restored tracker names are loaded from Android preferences for all saved devices so background notifications retain the right name.
- Fixed a Python syntax error in the auto-connect status message before the next APK build.


## V1.10.0 map, reconnection, notifications and data preservation

- Map markers display the saved tracker name and show one pin for each tracker's newest usable phone-based location. The History page keeps every sighting.
- Android reconnect handles failed and stalled direct connection attempts, deduplicates retries, increases delays up to two minutes, and uses Android BLE auto-connect for background retries when a saved tag returns to range.
- Android posts named notifications when a saved tracker connects or unexpectedly disconnects. A deliberate manual disconnect does not create a false lost-connection alert.
- The Android package ID and release signing identity stay unchanged for in-place updates. SQLite makes a safety snapshot with its online backup API before startup schema initialization; existing names, groups, settings, battery readings and location history are then opened in place.


## Updating without losing saved information

Install new APKs over the existing app using Android's update prompt. Do not uninstall Ciao Tracker or use Android's Clear storage option; those actions delete the app's private data. The package name and signing key must remain the same for Android to accept an in-place update. Before installation, the app checks that the downloaded APK belongs to the installed package, has a higher Android version code and matches the installed signing certificate. The app continues using the same private database path and keeps a SQLite safety copy named `ciao_tracker.safety-backup.db` beside the live database before startup initialization.

### Android says it cannot install the update

1. Open Android Settings for **Ciao Tracker → Install unknown apps** and enable **Allow from this source**. The app now checks this permission and can take you to the correct settings page.
2. Return to Ciao Tracker. It will retry the saved download automatically after the setting is enabled.
3. If the app reports a package, version-code or signing-certificate mismatch, do not uninstall the existing app. That diagnostic means Android cannot treat that APK as an in-place update. Keep the existing app and its saved tracker data until the mismatch is resolved.

The official GitHub release pipeline now verifies the APK certificate against its stable keystore and checks its package name/version before publishing. The SQLite safety copy is for recovery and is not a substitute for exporting important information to another device.

## V1.9.1 Android update download fix

- Load Android's `DownloadManager.Query` as its fully qualified nested Java class. This avoids Pyjnius resolving it as an invalid member on `DownloadManager` when checking APK download progress.
- Add a regression test covering the Android download-status query binding.


## V1.9.0 Android permission and crash hardening

- Re-check and request any missing Android runtime permissions on every launch; the prior saved flag can no longer suppress a missing Nearby Devices permission.
- Defer native Bluetooth service attachment until Nearby Devices permission is granted, including when permission is granted later from the Scan or Connect action.
- Catch page-construction exceptions and show an in-app error panel instead of allowing a tracker/scan page error to close the app.

## V1.9.0 Android update certificate fix

- Update checks use the bundled `certifi` CA certificate bundle instead of relying only on Android Python's potentially incomplete system CA store. This addresses certificate issuer verification failures when contacting GitHub Releases.
- APK downloads continue to use Android DownloadManager and platform TLS verification; certificate checks are not disabled.

A portrait-first Android Kivy application for Ciao Tech / iSearching-compatible Bluetooth Low Energy trackers, with phone GPS, camera remote, and persistent native Bluetooth monitoring.

## V1.9.0 first-startup permissions

- On the first Android launch, the app requests its current feature runtime permissions together: Nearby Devices/Bluetooth, phone location, camera, and notifications on Android 13+.
- Android may show multiple system permission sheets from the single request. Users can grant or deny each category independently; declined features explain or request access when used.
- The initial permission sequence is remembered and is not repeated in full on every launch. Current grants are re-read on later launches.
- Bluetooth connection startup waits for the initial permission sequence. The native BLE bridge can also initialize its Bluetooth adapter lazily if it was created before permission was granted.
- Special app access for installing APK updates is still requested by Android's installer when the user installs an update; it is not a normal runtime permission. Background location is not requested because continuous background GPS tracking is not currently implemented.

## V1.8.5 nearby scan reliability

- Android BLE scanner access is deferred until after Nearby Devices permission is granted. Service startup no longer calls the permission-protected scanner API prematurely.
- Scanner permission loss, Bluetooth-off state, scan startup failures and malformed scan callbacks are converted into visible app status/errors instead of uncaught UI-thread exceptions.
- BLE callback/UI event failures are isolated so a bad scan result cannot take down the Kivy event loop.
- Scan failure and completion paths reset the scan state, allowing another scan attempt.

## V1.8.4 GPS and update improvements

- GPS fixes are validated for legal coordinates and finite numeric values; zero-metre accuracy is preserved correctly.
- Weak fixes are ignored above the configurable accuracy limit (200 m by default). Live phone GPS coordinates expire after five minutes and are not reused for new tracker sightings.
- Sighting history stores the source, GPS provider, fix timestamp, accuracy, altitude and speed when available.
- Repeated Bluetooth detections are throttled: a new location is stored after movement beyond the configurable threshold (50 m by default), a 2-minute refresh, or the first detection, rather than on every scan.
- The map follows the newest phone GPS fix without rebuilding the whole map on every update. History distinguishes phone GPS, manual test coordinates and detections without a fresh fix.
- GitHub update checks run automatically at startup and then about once per day. Failed network checks back off for four hours. Automatic checks can be disabled in Settings. GPS accuracy and movement thresholds are also adjustable there.
- Update checks never silently download or install an APK. The user starts the download and approves Android's package installer.

## V1.8 automatic connection improvements

- Saved trackers now reconnect automatically when they are detected nearby.
- Android starts connections for saved, unpaused trackers when the app opens; the native foreground service persists the desired device addresses and retries after a disconnect, including while the app is backgrounded.
- Adding a newly discovered tracker starts its first connection automatically.
- PAUSE opts an individual tracker out of auto-connect. RESUME re-enables automatic connection. A manual DISCONNECT suspends auto-connect for that tracker for the current app session; pressing CONNECT resumes it.
- Unknown nearby devices are never auto-connected or paired.

## V1.7 correction and improvements

- Corrected the tracker's button mapping: **FFE1 is the physical button notification**. A double press is detected by receiving two FFE1 notifications from the same tracker within 450 ms.
- Corrected **2A19 to battery-only**. It is the standard Battery Level characteristic under service 180F and is never treated as a button event.
- Android's native foreground service performs the same timed FFE1 gesture detection, so Find My Phone continues to work while the Kivy screen is in the background.
- Preserved the actual parent GATT service UUID for every characteristic and notification so standard Battery Level and vendor events remain distinct.
- Continued the portrait/full-screen Android layout, fixed bottom navigation, larger phone touch targets, inline connection status and scan/stop controls.
- Preserved low-battery alert thresholds, one-alert-per-low-battery-episode behavior, existing SQLite history and V1.x database migration.

## Confirmed button and battery behavior

| Hardware event | App interpretation |
|---|---|
| One `FFE1` notification | One physical button press; if Camera is open and Wireless Shutter is enabled, take a photo after the 450 ms recognition window |
| Two `FFE1` notifications from the same tracker within 450 ms | Double press; start Find My Phone |
| `2A19` under standard Battery Service `180F` | Battery percentage only; update battery meter and low-battery alerts |
| `FF03` / `AE02` | Retained in the raw protocol log; not assigned a button action |

The app uses notification timing, not guessed payload bytes, to identify a double press. The 450 ms timing window can be tuned later if testing shows that this tracker firmware sends button notifications more slowly. No vendor-specific write is performed. The **Ring tracker** command uses only the standard Bluetooth SIG Immediate Alert service `1802/2A06`. Ringing continues until you press **STOP RING** on that tracker's card; STOP sends alert level `0x00`, while starting sends `0x02`. Each tracker can be started and stopped independently.

## Main app sections

1. **Tags** — scan, add, rename, group, pause/resume, connect, disconnect, ring and bulk-manage trackers. Saved, unpaused trackers automatically reconnect when they return to range. Displays battery, RSSI and connection state.
2. **Camera** — live preview, front/rear camera selection, manual picture capture and single-press wireless shutter.
3. **Map** — phone GPS location, tracker sightings, last-seen markers and GPS accuracy status.
4. **History** — saved sightings, signal history and CSV export.
5. **More** — tutorial, alert preferences, GPS controls and Bluetooth protocol diagnostics.

The Bluetooth tracker does not contain GPS. Every recorded location is the phone's position when that phone detects the tracker.

## Android background monitoring

The app includes a native Android `connectedDevice` foreground service. On app startup it requests permission if needed, then adds every saved, unpaused tracker to the service's desired connection list. The service owns each `BluetoothGatt` connection independently of the Kivy Activity. While monitoring is active it:

- Keeps listening for `FFE1`, `FF03`, `AE02` and standard Battery Level `2A19` notifications where exposed.
- Infers a double press from two `FFE1` notifications within 450 ms.
- Starts the repeating Find My Phone alarm and vibration natively, with a STOP action on its notification.
- Reconnects requested trackers after disconnection with increasing delays.
- Checks battery readings and issues low-battery notifications while the Activity is not visible.
- Saves desired tracker addresses and alert preferences so the service can restore them if Android recreates it.

Android requires a persistent foreground-service notification while the service is active. The app does not create a second in-app Bluetooth confirmation dialog. The app requests the permissions used by its features during first launch. Android may present separate system permission sheets, and users can decline any permission. Features can request declined access again when opened.

A foreground service is not a guarantee against force-stop, revoked permissions, Bluetooth being disabled, battery-saver policies or device-manufacturer process restrictions. The service must be tested on the actual phone. Current Android guidance recommends a `connectedDevice` foreground service for long-lived BLE connections and requires the matching manifest service type and permission on Android 14 and later. See [Android BLE background communication](https://developer.android.com/develop/connectivity/bluetooth/ble/background) and [foreground-service types](https://developer.android.com/develop/background-work/services/fgs/service-types).

## Android APK build (recommended: GitHub Actions)

Use the included cloud workflow instead of building inside WSL on a low-storage PC.
The workflow is `.github/workflows/android.yml`; it runs on a GitHub-hosted Ubuntu
runner, frees unused runner space, builds an ARM64 debug APK, runs the project tests,
and uploads the APK and build log as an artifact.

See [GITHUB_BUILD_GUIDE.md](GITHUB_BUILD_GUIDE.md) for complete instructions to create
a private GitHub repository, publish this project, start the workflow, and download
the APK. No WSL, Android SDK, or NDK needs to be installed on the computer.

The cloud build uses python-for-android `develop`, matching Python/host-Python 3.14.2,
Android API 36, NDK 28c, and `arm64-v8a` only to reduce disk use. Most newer Android
phones support ARM64. Add `armeabi-v7a` only if the target phone is confirmed to be
32-bit-only; that increases build storage and time.

A successful workflow build proves packaging completed; it does not prove BLE,
foreground-service, camera, GPS, or notifications work on the target phone. Those
still require installation and testing on the actual device.

## First phone test checklist

1. Install the debug APK and launch it. On first launch, review the Android permission requests for Nearby Devices, location, camera and notifications (where supported).
2. Open Tags, scan and add the tracker. It should connect automatically; no separate Connect tap is needed.
3. Confirm the ongoing **Ciao Tracker is monitoring** notification appears.
4. Lock the phone or switch to another app; confirm the monitoring notification remains.
5. Verify a saved, unpaused tracker automatically reconnects after moving out of range and returning.
6. Press the tracker once. The Android service should log one FFE1 notification; when Camera is open and Wireless Shutter is enabled, it should take one photo after the 450 ms detection window.
7. Double-press the tracker. Two FFE1 notifications within 450 ms should start the Find My Phone alarm and vibration. Stop it from the system notification or in-app acknowledgement screen.
8. Verify 2A19 changes update battery percentage only and never start Find My Phone.
9. Tap RING TAG and confirm the tracker continues alerting. Tap STOP RING and confirm it stops. Test this independently on each saved tracker.
10. Test battery warning threshold, disconnect/reconnect, phone restart, multiple trackers and battery-saver behavior.

## Low-battery alerts

- Default threshold: 20% (configurable from 1% to 50%).
- One alert per low-battery episode.
- Alert state rearms after the battery reaches threshold + 5 percentage points.
- Android can post a native notification while the app screen is backgrounded. 

## Data and project layout

The SQLite database lives in Kivy's application user-data directory, not inside the project ZIP. Existing tracker records, locations and settings are retained when replacing project files, provided the app's user-data directory is not deleted.

```text
Ciao_iSearching_Tracker_v1_8/
├── main.py
├── ciao_tracker/
│   ├── ble_android.py
│   ├── ble_manager.py
│   ├── button_events.py
│   ├── database.py
│   ├── location.py
│   ├── platform_permissions.py
│   └── signal_lab.py
├── android_src/com/ciaotracker/ble/
│   ├── BluetoothBridge.java
│   └── TrackerForegroundService.java
├── assets/find_phone_alert.wav
├── tests/
├── android_manifest_application.xml
├── android_manifest_extra.xml
├── buildozer.spec
├── requirements.txt
└── ideas.txt
```

SQLite tables keep tracker records, sightings, raw notifications, button capture sessions, button capture events, readable GATT values and settings. All notification records include the characteristic UUID, parent service UUID, received time and raw payload.

## Known limitations

- Real Android phone testing and APK compilation are still required; build and service behavior vary by Buildozer, Android version and device manufacturer.
- The 450 ms double-press interval is a software interpretation of two FFE1 events and may need adjustment after testing the tag's actual notification timing.
- Camera shutter works only while the app's Camera section is open. A single press while the app is in the background does not launch the camera.
- Phone GPS updates depend on location permission and a real GPS fix. Continuous background GPS recording is not implemented.
- `FF03` and `AE02` remain diagnostic-only until their event meanings are confirmed.

## Recommended APK build: GitHub Actions

This project now includes `.github/workflows/android.yml`. It builds the debug APK
on a GitHub-hosted Ubuntu runner and uploads the result as an Actions artifact, so
the local computer does not need to hold the Android SDK, NDK, or build tree.

See [GITHUB_BUILD_GUIDE.md](GITHUB_BUILD_GUIDE.md) for repository setup, starting a
cloud build, downloading the APK, and troubleshooting. The cloud build targets
ARM64 first to reduce storage use. The project has not yet been phone-tested.


## V1.8.1 cloud build note

The GitHub Actions workflow now installs the Android SDK into Buildozer's own SDK directory, accepts Android SDK licenses, exposes `sdkmanager` at the path expected by Buildozer, and verifies that the Android Build Tools `aidl` executable exists before compilation. `aidl` is an Android SDK Build Tools utility; it is not a Python package or an app permission.


## V1.8.2 cloud build compatibility fix

The GitHub Actions workflow now normalizes Android command-line tools into both
layouts expected by the current toolchain: `cmdline-tools/latest/bin` for
python-for-android's `avdmanager` target lookup, and `tools/bin` compatibility
links for Buildozer/python-for-android. This fixes the SDK lookup failure seen
when setup-android installs the command-line tools in a versioned directory
such as `cmdline-tools/22.0`.


The V1.8.2 cloud workflow uses python-for-android's currently recommended NDK
release, r28c. It also creates both the `cmdline-tools/latest` path needed for
P4A's `avdmanager` target detection and the legacy `tools/bin` links used by
Buildozer/P4A SDK helpers.


## GitHub release updates

Automatic checks run when the app starts and about once per day by default. Open Settings → App Updates to see the last result, switch automatic checks on/off, or use Check Now. When a newer public GitHub Release is available, the app offers its APK asset for download.
Android will ask the user to confirm installation; Android does not allow this app
to silently replace its installed APK. Successful main-branch cloud builds publish
the versioned APK to GitHub Releases.


### Stable signing key required for seamless Android updates

Before the first installable GitHub Release, create a persistent Android debug
keystore and add its base64 contents as the repository Actions secret
`CIAO_ANDROID_DEBUG_KEYSTORE_BASE64`. Use the same keystore for every release;
Android only accepts an in-place APK update when the signing certificate matches.
For this debug build the keystore alias and both passwords must be
`androiddebugkey` / `android`. Without this secret, Actions can still upload a
test APK artifact, but it deliberately will not publish a release that the app's
updater could offer as an in-place update.
