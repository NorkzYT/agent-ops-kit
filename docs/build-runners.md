# Build-only workers for Orca and Hermes

Linux owns all edits and pushes. The Mac pulls a snapshot of the exact
pushed app commit from a Linux queue. It never needs a GitHub login, an
AI account, a Hermes gateway or an Orca server. The queue accepts one
registered Tailscale IPv4 per platform and uses a pinned TLS certificate
and a per-worker token. No prompt, shell command or Git checkout travels
with the job.

Keep app names and paths outside the kit. Create
`~/.local/state/agent-ops-kit/builds/recipes.json` on Linux with mode 0600.
Each key selects one or two apps in order. Each row specifies a directory
under `apps/`, scheme, simulator family, bundle ID and whether to run XcodeGen.
List the default recipe for a clone first. Optional exclusions are relative
to `apps/` and can omit a separate package containing symlinks.

```json
{
  "phone": {
    "path": "/absolute/path/to/clone",
    "apps": [["ios", "Phone", "iphone", "org.example.Phone", false]],
    "exclude": ["ios/SeparateTests"]
  }
}
```

The installer embeds the approved app list in the worker before hashing it.
For changes, drain existing jobs, review the preview and refresh both the
queue and the worker with the new checksum. Simulator runs use Debug, disable signing, create
temporary devices, build, test, install, launch and take a screenshot.
The runner checks the bundle ID and test counts. No release or submission
step exists. If the separate BrowserStack gate is active the workflow
blocks for a signing lane.

## Install

Use a dedicated standard Mac login with Python 3.9+, Xcode 16 or later
selected, XcodeGen and an available iOS 18+ simulator of each family. Sign
in to the desktop and keep it awake. Use an isolated account or disposable
VM for trusted project branches. Build scripts, dependencies and tests run
with that account's permissions and can use the network. Keep credentials,
personal projects and signing keys out of it. The runner marks exported
files read-only, sets macOS user immutable flags during the build, and
rechecks hashes. These checks cannot sandbox hostile code.

Check the SDK and installed simulator runtimes from the build account.

```bash
xcrun --sdk iphonesimulator --show-sdk-version
xcrun simctl list runtimes
xcrun simctl list devices available
```

The SDK and runtime are separate downloads. In Xcode → Settings →
Components, install the iOS runtime matching the SDK. Keep other runtimes.
In Window → Devices and Simulators, create an iPhone and an iPad for
that runtime if missing. At build time the runner checks the scheme's
eligible destinations, prefers the SDK's major and minor version, then
uses the newest eligible runtime. A missing destination blocks the job
before simulator creation. Use a fresh job key after fixing the Mac.

On the Linux coordinator with the existing Hermes lane and reviewer profiles,
use local clones with read access to their GitHub origins. Replace the host
name and paths for the installation. The first installer command previews
the registry. Run the activation steps only with infrastructure approval.

```bash
python3 -B -m unittest discover -s scripts/tests -p test_build_runners.py
python3 -B -m unittest discover -s scripts/tests -p test_kanban_workflow.py -k BuildQueue
python3 -B scripts/build-runners/install.py --mac imac
python3 -B scripts/build-runners/install.py --mac imac --activate
python3 scripts/apply-dev-workflow.py --build-only --plan
python3 scripts/apply-dev-workflow.py --build-only --apply
```

Run the printed Mac command once from that account in Terminal. It checks
the installer hash, pins the server certificate, pairs and installs a
LaunchAgent. Pairing lasts an hour. Rerun the Linux activation command to
reopen pairing for an unpaired worker. Paired workers retain their token.
Allow only the intended worker to reach TCP 9447 over Tailscale. The Mac
opens no inbound port. Bootstrapping trusts the first pairing from that
device during the window. Protect local access to it.

If setup says `Use a standard build-only account`, create a **Standard**
user such as `build-worker` in System Settings → Users & Groups. Use Fast
User Switching to sign in to its desktop and run setup there in Terminal.
The installer rejects administrators and root before pairing. It needs
the build user's GUI session to register its LaunchAgent. Keep the operator
signed in and check that Tailscale still reaches the queue after switching.

If `launchctl bootstrap gui/…` fails with **125**, pairing has already
succeeded. Keep `~/.kit-build/config.json` private. Use Switch User to
sign in to the build account's desktop. SSH and `su` alone cannot create
that desktop session. The saved LaunchAgent should load at login.
In Terminal on that desktop, check the login, plist and service.

```bash
whoami
stat -f '%Su' /dev/console
plutil -lint "$HOME/Library/LaunchAgents/local.agent-ops-kit.build.plist"
launchctl print "gui/$(id -u)/local.agent-ops-kit.build" | head -20
```

Both names should match the build user. If the plist passes and the
service is missing, run this once from the same desktop without sudo.

```bash
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/local.agent-ops-kit.build.plist"
```

Confirm the first poll on Linux with the `mac.seen` check below. An
installer retry leaves a loaded agent running. To apply an update, wait
until builds finish, then sign out of the build account and back in.

The Linux workflow apply step backs up changed files, updates the coordinator,
existing relays and reviewer, and marks the shared board build-only.
Old unstarted peer cards require new intake. No gateway restart is needed.
Keep any unrelated desktop operator and legacy services separate. Retire
old agents only after a real build passes. The isolated Ollama account
has no automatic access to the host queue or GitHub.

## Use

In a new regular Hermes chat in the project, ask for the feature, the target
app and simulator tests. Use `--lane mac --mobile ios` at workflow intake
with a stable request key. The registered origin selects the first matching
recipe. Use `--build-project phone` to choose a specific registered recipe.
Windows can stay offline. The Kanban round sends failures
to the Linux writer and passes successful runs to independent review.

For a direct build of an already pushed branch, run from the Linux project
directory. Substitute your registered recipe. Direct jobs test once and carry no
coding or review card. Repeating the same key, branch and SHA reuses the job.
Use a fresh `--key` for an intentional rerun.

```bash
queue="$HOME/.local/share/agent-ops-kit/builds/build_queue.py"
python3 -IB "$queue" submit phone "$(git branch --show-current)" "$(git rev-parse HEAD)"
python3 -IB "$queue" list
python3 -IB "$queue" status <run-id>
```

Linux checks the remote branch head before making each new snapshot. Later
pushes need a new job. Only a matching lease can submit results. Jobs persist
in `~/.local/state/agent-ops-kit/builds/`. The worker polls every ten seconds
and runs one job at a time. An abandoned job gets one retry when the worker
polls after the three-hour lease expires. Kanban runtime limits still apply.
A queue entry alone proves no tests ran.

The coordinator receives counts, failure excerpts and artifact paths.
Logs, screenshots and result bundles remain on the worker under
`~/.kit-build/`. Keep enough free disk for these files. Inspect the last
poll time and the service on Linux with

```bash
stat ~/.local/state/agent-ops-kit/builds/mac.seen
systemctl --user status kit-build-queue.service
```

If the marker is absent, check pairing, the Mac login and
`~/.kit-build/runner.log`. For maintenance, stop new intake, let running
jobs finish, and stop the services. Stopping the queue leaves peer dispatch
disabled. On Linux run

```bash
systemctl --user disable --now kit-build-queue.service
```

On the Mac run

```bash
launchctl disable "gui/$(id -u)/local.agent-ops-kit.build"
launchctl bootout "gui/$(id -u)/local.agent-ops-kit.build"
```

## Test Mac recovery before travelling

1. Pair the phone with Linux using [Orca Mobile](https://orca.dev/docs/mobile)
   over Tailscale. Keep optional Mac terminal access and release signing
   under the operator account. Test desktop control through RustDesk.
2. Use wired networking and reserve the Mac's LAN address. Enable restart
   after power loss where supported and prevent system sleep on AC power.
   Keep FileVault on. The [macOS Tailscale client](https://tailscale.com/docs/how-to/run-unattended)
   needs a login session, so keep a separate path to the LAN.
3. On Apple silicon with macOS 26 or later, [FileVault supports SSH unlock](https://support.apple.com/guide/security/sec8447f5049/web)
   after restart. Enable Remote Login for the FileVault-authorized operator
   only. From the Linux terminal on the same LAN, connect to the Mac's LAN
   address and verify the SSH host key while on site. Keep a trusted person
   or remote console available if preboot access fails.
4. With the queue idle and someone on site, restart the Mac and test from
   the phone on cellular. Verify disk unlock, RustDesk at the login screen,
   both desktop logins and Tailscale. Sign in to the build desktop after
   each restart. Confirm that the `mac.seen` timestamp on Linux advances
   between checks, then run a simulator job. A reachable Mac alone does
   not prove the worker has resumed.

## Windows later

The initial Windows recipe supports a .NET solution at the repository root.
It runs Debug build and test and checks TRX counts. Register it by adding
`--windows <tailnet-hostname> --dotnet <clone>` to the Linux installer
commands above. Run the printed PowerShell command in a dedicated standard
Windows desktop account with Python 3, curl and the .NET SDK. It registers
the limited KitBuild logon task. Keep the session signed in. This recipe
does not build iOS, Android or installers.

## Android testing on the Linux desktop

Use a separate API 36 Google APIs x86_64 virtual device. Android Studio is
optional on a workstation with JDK 17, SDK command-line tools, platform
tools, build tools 36.0.0, platform 36 and read/write access to KVM.
Start in your app checkout. Adjust the toolchain root if needed.

```bash
export JAVA_HOME="$HOME/android-toolchain/jdk" ANDROID_HOME="$HOME/android-toolchain/sdk"
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export PATH="$JAVA_HOME/bin:$ANDROID_HOME/cmdline-tools/latest/bin:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator:$PATH"
sdkmanager --sdk_root="$ANDROID_HOME" emulator 'system-images;android-36;google_apis;x86_64'
emulator -accel-check
avdmanager create avd -n Android_Staging -d pixel_6 -k 'system-images;android-36;google_apis;x86_64'
```

Create the AVD once. For subsequent runs, export the same variables and
check `adb devices`. If port 5554 is unused, launch it from the desktop
account with a graphical session. The transient service survives closing
the terminal. It ends at shutdown.

```bash
systemd-run --user --unit=android-staging-emulator --collect \
  --setenv=ANDROID_HOME="$ANDROID_HOME" --setenv=ANDROID_SDK_ROOT="$ANDROID_HOME" \
  --setenv=PATH="$PATH" "$ANDROID_HOME/emulator/emulator" @Android_Staging \
  -gpu software -no-audio -no-boot-anim -no-snapshot -no-metrics -port 5554
```

Wait for boot. Confirm the device before installing the staging APK.
Keep the staging Firebase file in its ignored location. Set `APK` to the
built APK path and `STAGING_ID` to the expected staging application ID.

```bash
(
  set -euo pipefail
  export ANDROID_SERIAL=emulator-5554
  adb emu avd name | tr -d '\r' | grep -x Android_Staging
  test "$(adb shell getprop sys.boot_completed)" = 1
  "$ANDROID_HOME/build-tools/36.0.0/aapt" dump badging "${APK:?}" | grep -F "package: name='${STAGING_ID:?}'"
  adb install -r "$APK"
)
```

### Control Android from a paired Orca desktop

A paired desktop can list Android devices even when its native Mobile
Emulator pane only connects to remote iOS simulators. CLI attachment
alone does not confirm a picture or working controls. Use a Browser
pane on that desktop for Android. This needs a visible paired Orca client,
ADB, FFmpeg, Python 3 and user systemd on Linux.

From an Orca terminal in the target checkout on Linux, choose the booted
staging emulator from `adb devices -l`. Adjust the kit location and serial.

```bash
bash /opt/repos/agent-ops-kit/scripts/android-viewer/open.sh emulator-5554
```

Wait for **Live**. Click to tap, drag to swipe, hold to long-press, and
use the Android keyboard. The viewer uses the selected ADB transport,
streams a portrait display through memory and listens only on Linux
loopback. Keep the viewer URL private. The pane can briefly reconnect
each minute as Android renews the stream. Paused or hidden tabs send an
authenticated heartbeat once a minute while their timers run. This keeps
the connection available without requesting images. Closing the viewer,
disconnecting or suspending the desktop for 15 minutes can let it expire.

If a previous URL shows `ERR_SOCKS_CONNECTION_FAILED` or the emulator
has restarted, run this from the project terminal on the Linux workstation.
It replaces only the viewer for that serial, leaving the app and data intact.
Use the newly opened **Android · Live** tab.

```bash
bash /opt/repos/agent-ops-kit/scripts/android-viewer/open.sh --replace emulator-5554
```

To end access immediately, run `systemctl --user stop kit-android-emulator-5554`.

For a nonstandard SDK location and no existing `~/Android/Sdk`, create
a link on the server.

```bash
mkdir -p "$HOME/Android"
ln -sT "$ANDROID_HOME" "$HOME/Android/Sdk"
```

In the regular Hermes chat give the task the SDK location, exact serial and
AVD name. Ask it to verify the package and use synthetic staging data only.
Use the Linux desktop for email verification. Keep credentials and codes
out of chats, screenshots and test logs. Verify an existing session before
creating another test identity. Never clear app data on an unrelated device.
