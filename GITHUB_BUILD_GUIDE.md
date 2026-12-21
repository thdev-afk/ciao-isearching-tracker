# Build the Ciao Tracker APK with GitHub Actions

This project includes a GitHub Actions workflow at `.github/workflows/android.yml`.
It builds the Android debug APK on a GitHub-hosted Linux runner, so the Windows PC
and its WSL virtual disk do not store the Android SDK, NDK, or intermediate files.

## Build settings

- Python host environment: 3.14.2
- python-for-android: `develop`
- Android API: 36
- Android NDK: 28c (P4A recommended)
- Android minimum API: 26
- ABI: `arm64-v8a` only, to keep the first cloud build smaller
- Output: debug APK uploaded as a GitHub Actions artifact

Most newer Android phones support ARM64. If the target device is 32-bit-only,
change `android.archs` in `buildozer.spec` to `arm64-v8a, armeabi-v7a` and expect
a larger, longer build. Do not make this change until you know the phone needs it.

## 1. Create a private GitHub repository

1. Sign in to GitHub in a web browser.
2. Create a new repository named `ciao-isearching-tracker`.
3. Set visibility to **Private** unless you explicitly want the source code public.
4. Do not initialize the repository with a README, license, or `.gitignore` because
   this folder already contains those files.

## 2. Upload this project from Windows

The easiest reliable method is GitHub Desktop (it preserves the hidden `.github`
workflow folder):

1. Extract the project ZIP.
2. In GitHub Desktop, choose **File → Add local repository** and select the extracted
   `Ciao_iSearching_Tracker_v1_8` folder. If it says this is not a repository,
   choose **create a repository** in that existing folder.
3. Make the first commit with a message such as `Add Ciao Tracker V1.8.2`.
4. Publish the repository to GitHub and choose **Private**.

Alternatively, with Git installed, open PowerShell in the extracted project folder:

```powershell
git init -b main
git add .
git commit -m "Add Ciao Tracker V1.8.2"
git remote add origin https://github.com/YOUR-USERNAME/ciao-isearching-tracker.git
git push -u origin main
```

Replace `YOUR-USERNAME` with your GitHub username. GitHub may open a browser window
to sign in. The `.gitignore` excludes `.venv`, `.buildozer`, `bin`, databases and
other local build/runtime data; do not force-add those folders.

## 3. Start the cloud build

1. Open the repository on GitHub.
2. Select **Actions**.
3. Open **Build Ciao Tracker Android APK**.
4. Select **Run workflow → Run workflow**.

A push to `main` also starts a build automatically. The workflow runs project tests
first, then builds the APK. It does not need any GitHub secrets or account tokens.

## 4. Download the APK

When the workflow finishes:

1. Open the completed workflow run.
2. Scroll to **Artifacts**.
3. Download `ciao-tracker-android-N` (the run number varies).
4. Extract the downloaded artifact ZIP. It contains the APK if the build succeeded,
   and `build.log` for diagnostics.
5. Transfer the APK to the Android phone and install it. Android may ask you to
   allow installation from the file/browser app used to open it.

The workflow keeps artifacts for seven days. Download the APK before that expires.

## 5. If the build fails

The workflow uploads `build.log` even when the build step fails. Download the artifact
and inspect the first actual `ERROR`, `error:` or failed patch above the final
Buildozer summary. The workflow also prints free disk space and checks whether
`libSDL2_mixer.so` and `libSDL2_ttf.so` were generated.

GitHub's standard Ubuntu runner has limited local SSD space. This workflow frees
unneeded preinstalled tools and builds only ARM64. If the cloud runner still runs
out of disk, the next option is a GitHub larger runner (which may require a paid
plan), not another WSL build on the full Windows drive.

## Important testing note

A successful APK build only proves that packaging completed. The APK still needs
testing on the actual Android phone, especially BLE permissions, the foreground
service, background reconnection, button timing, camera, and notifications.


## V1.8.2 SDK command-line tools compatibility

The workflow locates the installed `sdkmanager` and `avdmanager`, creates a
`cmdline-tools/latest` alias to the runner's versioned command-line tools folder,
and creates legacy `tools/bin` links for both commands. The workflow checks that
`avdmanager list target` succeeds before starting the Python-for-Android build.

V1.8.2 uses NDK r28c, currently recommended by the P4A develop branch. It
normalizes the SDK command-line tool directory by linking the installed version
(e.g. `cmdline-tools/22.0`) as `cmdline-tools/latest` and adds `sdkmanager` and
`avdmanager` links under `tools/bin`. This is required because P4A's target lookup
checks for `avdmanager` at `cmdline-tools/latest/bin/avdmanager` or
`tools/bin/avdmanager`; seeing `sdkmanager` on `PATH` alone is not sufficient.
