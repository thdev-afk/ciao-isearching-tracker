[app]
title = Ciao Tracker
package.name = ciaotracker
package.domain = org.ciaotracker
source.dir = .
source.include_exts = py,kv,png,jpg,jpeg,atlas,md,txt,wav
android.add_src = android_src
android.extra_manifest_xml = android_manifest_extra.xml
android.extra_manifest_application_arguments = android_manifest_application.xml
version = 1.8.3
# Cloud Android builds use the python-for-android develop branch.
# Keep python3 and hostpython3 on the same version.
p4a.branch = develop
requirements = python3==3.14.2,hostpython3==3.14.2,kivy,plyer,kivy-garden.mapview,pyjnius
orientation = portrait
fullscreen = 1
android.window_softinput_mode = adjustResize

# Android permissions used by the current V1 features.
android.permissions = INTERNET,BLUETOOTH,BLUETOOTH_ADMIN,BLUETOOTH_SCAN,BLUETOOTH_CONNECT,ACCESS_FINE_LOCATION,ACCESS_COARSE_LOCATION,CAMERA,POST_NOTIFICATIONS,VIBRATE,FOREGROUND_SERVICE,FOREGROUND_SERVICE_CONNECTED_DEVICE,REQUEST_INSTALL_PACKAGES
android.api = 36
android.minapi = 26
android.ndk = 28c
# Start with 64-bit ARM to reduce cloud runner disk use. Add armeabi-v7a later
# only if the target phone is confirmed to require a 32-bit APK.
android.archs = arm64-v8a
android.private_storage = True
android.allow_backup = False
android.accept_sdk_license = True

[buildozer]
log_level = 2
warn_on_root = 1
