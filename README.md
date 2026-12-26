<p align="center">
  <img src="docs/brand/lynx-studio-icon-256.png" alt="Lynx Studio" width="96">
</p>

<h1 align="center">Lynx Studio</h1>

Lynx Studio is a Linux desktop app for recording raw, time-synced data from a multi-sensor lidar rig, for later SLAM and odometry work. It records a **Hesai Pandar40P** and a **Livox Mid-360** (with its built-in IMU) at full rate, with the PC acting as the PTP master for both lidars. The app is five steps in the order of the work: **Connect**, **Sync**, **Calibrate**, **Record** and **Review**. You get a live point-cloud view of both lidars together, a replay viewer for finished recordings, Livox-to-Hesai self-calibration, and a Sync step that says whether the clocks are locked and fixes the network and PTP setup for you. The recorder runs as its own process, so a recording keeps going if the window is closed or crashes. Its Design window plans a rig before it is built: where each sensor goes on the vehicle, what it sees and where the blind spots are. Until version 0.4.8 the app was called **Lynx Recorder**; `sudo apt upgrade` moves an existing install over, settings included.

<p align="center">
  <a href="docs/video/lynx-recorder.mp4"><img src="docs/video/lynx-recorder-teaser.gif" alt="The recorder in 35 seconds, filmed before the rename (click for the full video)" width="100%"></a>
  <br><sub>The recorder in 35 seconds, filmed when the app was still called Lynx Recorder. Click for the full video (<a href="docs/video/lynx-recorder.mp4">MP4</a>). Its processing app, <b>Lynx Forge</b>, installs from the same apt repository.</sub>
</p>

## Features

- **Connect:** one row per sensor saying what it is doing, with its address and figures under Details, and Start / Stop sensors.
- **Sync:** PTP master clock, the Hesai's offset over the last five minutes, and a list of checks (lidar clocks, frame timing, network, buffers). A check the app can fix has a **Fix** button (network address, receive buffer, shared clock) that runs through a small root helper with no password prompt; other problems show the command.
- **Calibrate:** Livox-to-Hesai and camera-to-lidar (ChArUco board or ZED depth). Nothing changes until you use the result, and earlier calibrations are listed.
- **Record:** the point cloud of both lidars, camera and IMU views, a status card that says whether data is arriving, and per-sensor rate, packets per second, PTP offset and lost packets under Options. **Record**, then **Stop and save**, with a recording name.
- **Raw, lossless recordings:** the packets as they arrived, each stamped with the host receive time, the sensor's own time and a per-packet sync flag. A crash loses at most the last 0.5 s.
- **Review:** recording library, 3D viewer (both lidars, Hesai or Livox), timeline with dropouts and PTP state, stepping, playback and the motion strip.
- **rviz2-style display options** on every viewport: colour by sensor, intensity, axis or height, gradients, range, point size and decay time.
- **Design** (its own window, from Settings, **Design a sensor rig…**, or Ctrl+6, or `lynx-studio --design`): plan a sensor rig on a vehicle. The vehicle and its sensors in four views (top, front, left, 3D); move a sensor with arrows, by dragging it across the bodywork, or by typing its pose; the blind area around the vehicle at object heights of 0.15 to 1.75 m, the car's shadow per lidar, stereo-valid depth, and a look through each camera. Undo / redo, designs saved as `.lynxrig` files, poses exported as JSON, pictures as PNG.
- **Black and White themes**, a splash screen and a faint Lynx Studio watermark in the 3D views (Settings can hide it), and two Ubuntu releases supported from one source tree.

## Screenshots

Sensors in Connect, Sync and Record are simulated (a generated test capture); Calibrate and Review show a real recording of one floor. The Calibrate result is an example made for the picture, not a calibration run.

<table>
  <tr>
    <td><img src="docs/screens/connect.png" alt="Connect"><br><sub><b>Connect</b>: every sensor in one list (simulated sensors)</sub></td>
    <td><img src="docs/screens/sync.png" alt="Sync"><br><sub><b>Sync</b>: the clocks and their checks (simulated sensors)</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screens/calibrate.png" alt="Calibrate"><br><sub><b>Calibrate</b>: the two lidars now and with a new result (example result)</sub></td>
    <td><img src="docs/screens/record.png" alt="Record"><br><sub><b>Record</b>: the live view and the Record bar (simulated sensors)</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screens/review.png" alt="Review"><br><sub><b>Review</b>: library, timeline, stepping (a real recording)</sub></td>
    <td><img src="docs/screens/record-white.png" alt="Record, White theme"><br><sub>The White theme (Record, simulated sensors)</sub></td>
  </tr>
</table>

How the screens are built, for whoever changes them: [docs/ui-guide.md](docs/ui-guide.md).

## Supported hardware and OS

| | |
|---|---|
| Lidars | Hesai Pandar40P (dual return, UDP 2368, PTC 9347); Livox Mid-360 (ports 56301 / 56401, control 56100 / 56101) |
| OS | Ubuntu 22.04 (jammy) and Ubuntu 24.04 (noble), amd64, with a desktop session |
| Python | The system Python (3.10 on 22.04, 3.12 on 24.04); the package carries its own virtual environment |
| Network | A wired NIC for the lidars, managed by NetworkManager (the address Fix uses `nmcli`). Software PTP timestamps work on any NIC |
| Graphics | OpenGL 3.3 (Mesa or the NVIDIA driver) |

## Install

Add the Lynx Studio apt repository once (Ubuntu 22.04 or 24.04), then install with apt, which pulls in the dependencies (linuxptp, polkit, Qt runtime libraries):

```bash
BASE=https://github.com/lynx-robotics-lab/lynx-studio/releases/download/apt-$(. /etc/os-release; echo $VERSION_CODENAME)
sudo curl -fsSLo /usr/share/keyrings/lynx-recorder.gpg $BASE/lynx-recorder.gpg
echo "deb [signed-by=/usr/share/keyrings/lynx-recorder.gpg] $BASE/ ./" | sudo tee /etc/apt/sources.list.d/lynx-recorder.list
sudo apt update && sudo apt install lynx-studio
```

Upgrades then come with `sudo apt update && sudo apt upgrade`. The same repository has **Lynx Forge**, which processes the recordings: `sudo apt install lynx-forge`. Without the repository, download the `.jammy` or `.noble` deb from the [latest GitHub Release](https://github.com/lynx-robotics-lab/lynx-recorder/releases/latest) and run `sudo apt install ./<file>.deb`.

The installer adds the user who ran `sudo` to the `lynx-recorder` group (its name from before the rename). **Log out and in again** (reboot if user lingering is on: `loginctl show-user $USER -p Linger`) so the group is active: its members run Sync's Fix buttons without a password. Other users: `sudo usermod -aG lynx-recorder USER`. Then start **Lynx Studio** from the application menu, or run `lynx-studio`. Check an install with `lynx-studio --self-test`. What changed in each version: [CHANGELOG.md](CHANGELOG.md).

The package installs the app and its private Python environment in `/opt/lynx-studio`, the command in `/usr/bin`, the root helper in `/usr/libexec/lynx-recorder`, a polkit rule, a `lynx-ptp4l@.service` systemd template (never enabled at boot) and a linuxptp config. It does **not** change your network settings; the app does that, on request (see below). Your settings (`~/.config/lynx-studio`) and recordings are never touched by installing, upgrading or removing.

To remove: `sudo apt remove lynx-studio`. To also drop the group, the helper's settings and the config files: `sudo apt purge lynx-studio`.

> `install.sh` and `uninstall.sh` in the repository root are a **developer fallback**: `sudo ./install.sh` builds from source and installs to the same locations without a package. Use the `.deb` for everything else.

## First-time rig setup

1. **Lidar addresses.** The app expects the Hesai at **192.168.1.201** and the Livox at **192.168.1.3**. If yours differ, open **Settings** on the Hesai or Livox row of **Connect** and enter them; that changes what the app uses, not the lidars. When a preview or recording starts the app sets the Hesai clock source to PTP, sync angle 0 and UDP sequence on, and tells the Livox to stream to the PC.
2. **Host address.** The PC needs **192.168.1.100/24** on the NIC the lidars are plugged into (through a switch). Do not set this by hand: on **Sync** press **Fix the network address** and the app adds the address with NetworkManager (`nmcli`, as an extra address on the NIC's connection, so an existing LAN address keeps working).
3. **Socket buffers.** Press **Raise the receive buffer** on Sync (or **Fix** on the "Receive buffer" check): it raises `net.core.rmem_max` to 16 MB so no packets are dropped at 3,600 packets/s.
4. **PTP.** When the app opens it starts `ptp4l` on the rig NIC (software timestamping, no password). Sync says the clocks are in sync once the Hesai is locked and the Livox is synced, usually in 20 to 30 seconds. When the app closes it stops `ptp4l` again, unless **Keep PTP running after closing** is ticked in Settings (the gear), or a recording is still running in the background. `ptp4l` is a system service: if the app crashes it keeps running and the next launch reuses it.
5. **Optional NIC pin.** If a machine has several NICs, a root-owned file `/etc/lynx-recorder/rig-nic` containing one NIC name (for example `enp5s0`) limits the helper to that NIC. Without the file the helper accepts any physical NIC.

Sync's title reads **Clocks are in sync** when the rig is ready to record.

## Quick start

- **Connect:** press **Start sensors** (or tick "Start live preview when the app opens" in Settings). Each sensor's row says what it is doing.
- **Sync:** wait for **Clocks are in sync**, or press the button for the problem it names.
- **Calibrate:** press **Start calibration** on a still part of a recording chosen on the timeline, or on live frames (start the sensors first, with both lidars shown on Record). Compare the lidars as they are with the new result, then **Use the new one** or **Keep the old one**.
- **Record:** type a name and press **Record** (it starts the sensors if they are stopped). Press **Stop and save** to finish. Ctrl+R does both while the sensors run, though not within a second of a recording starting or ending. If the lidars are not synced the bar says so, and the recording flags its timestamps as unsynced.
- **Review:** pick a recording from the list and step or play through it. **Both**, **Hesai** and **Livox** over the 3D view choose which lidar it shows; with the Livox alone the step buttons move by its own frames. The strip beside the list (or F9) folds the list away.

## Recordings

Recordings go to `~/LidarRecordings` (change it in Settings), one folder per session named `<YYYY-MM-DD_HH-MM-SS>_<name>`:

```
session.json            metadata: sensors, start/end, packet counts, stop reason, final status
hesai.rpk               raw Hesai UDP payloads
livox_points.rpk        raw Livox point payloads
livox_imu.rpk           raw Livox IMU payloads
*.idx                   frame index cache (rebuilt if missing)
hesai_correction.dat    Hesai angle correction read from the lidar
calibration.json        the Livox-to-Hesai extrinsic in effect
events.jsonl            sync changes, dropouts, PTP status
```

Each record holds the packet, the host receive time (kernel timestamp), the sensor's own time and a sync flag (unknown, unsynced or PTP). Decoding happens at replay time, so nothing is lost to a decoder bug. The full layout is in [`docs/recording-format.md`](docs/recording-format.md); `rig-dump` turns a session into `.npy` files and `rig-pcap2rec` imports a pcap capture.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| "Lidar not found", `rigd` exit code 4 | The Hesai or Livox does not answer: cable or switch, lidar not powered, or the PC has no address in 192.168.1.0/24 | Check Sync and press **Fix the network address**. Ping 192.168.1.201 and 192.168.1.3. Check the lidar addresses under Settings on Connect |
| "Port busy", exit code 2 | Another program holds UDP 2368, 56301 or 56401: ROS drivers, PandarView, Livox Viewer | `rigd` names the programs holding the ports. Stop them (for example the ROS launch files) and start again |
| "Not synced" / PTP never locks | `ptp4l` is not running, runs on another NIC, or runs without `-S` (software timestamps) so the lidars never see a master; or the Hesai clock source is not PTP | Press **Start the shared clock** on Sync (starts `lynx-ptp4l@<nic>`, software timestamping). Check the NIC named on Sync. Wait 30 s. The app sets the Hesai clock source to PTP itself when it starts |
| Livox shows unsynced | The Livox clock is more than 10 ms off the PC, or it is in PTP holdover (it still reports PTP while drifting) | Let `ptp4l` run for 30 s so the Livox resynchronises. If it stays unsynced, power-cycle the Livox. Recordings keep flagging those packets as unsynced |
| Frames freeze or skip | The socket receive buffer is too small, or the tap drops frames while the GUI is busy | Press **Raise the receive buffer** on Sync (16 MB). Keep the preview window visible and close heavy programs. Recording itself is not affected by view drops |
| Recording stopped by itself | Disk full: the app warns at 30 minutes of space and stops cleanly at 2 GB free (`stop_reason: disk_full`) | Free space or change the recordings folder (Settings). The recording up to that point is complete |
| No 3D view, black viewport | OpenGL 3.3 unavailable: no GPU driver, a remote or virtual display | Install the GPU driver or Mesa (`sudo apt install libgl1-mesa-dri`). Run `glxinfo -B`. The app shows a message instead of points when GL fails |
| App does not start, or crashes at launch | PySide6 6.12 corrupts Python 3.10 reference counts; the package pins 6.11 on 22.04 | Use the supplied package or `scripts/dev-setup.sh`, which choose the right version. From source on Python 3.10 keep `PySide6-Essentials<6.12`. Run `lynx-studio` in a terminal to see the error |
| SBG is not found, or another serial device gets probed | Serial ports are probed in order, and `ttyUSBn` numbers change with plug order | On Connect press **Pin this device** on the SBG row. This names the adapter `/dev/lynx-sbg` by its USB serial number (`sudo /usr/libexec/lynx-recorder/lynx-rig-helper serial pin sbg ttyUSB0` does the same); `serial unpin sbg` removes it. Adapters without a USB serial number cannot be pinned |
| Password prompts on a Fix button | The `lynx-recorder` group is not active in your session | `id -nG` must list `lynx-recorder`. Log out and in (a new terminal is not enough). Or `sudo usermod -aG lynx-recorder $USER` first |
| Remove everything | | `sudo apt purge lynx-studio`. Your `~/.config/lynx-studio` and recordings stay; delete them by hand if wanted. A secondary rig address added with `nmcli` is a NetworkManager setting: remove it in the network settings |

## Known limitations

- The Livox reports only a sync flag, with no offset number; the app judges it by comparing the sensor time with the PC clock (10 ms tolerance).
- Timestamps come from **software** timestamping on the PC. Hardware timestamping needs a NIC that supports it. Expect offsets within a few hundred microseconds.
- GPS + PPS timing is not available yet.
- amd64 only; Ubuntu 22.04 and 24.04 only.

## Build from source and test

Needs Rust (cargo), Python 3.10+ and a C toolchain.

```bash
scripts/dev-setup.sh                       # app/.venv with PySide6 + rigpy, and release builds of rigd and rig-tools
app/.venv/bin/lynx-studio                # run it (starts rigd as a detached child)

cd core && cargo test --workspace          # Rust tests
LYNX_TESTING=1 app/.venv/bin/pytest app/tests     # app tests: offscreen, no lidars; they replay a pcap through rigd
```

Build the packages (Docker needed; each builds in a clean container of that release):

```bash
packaging/build-deb.sh ubuntu:22.04        # dist/lynx-studio_0.4.8~jammy_amd64.deb
packaging/build-deb.sh ubuntu:24.04        # dist/lynx-studio_0.4.8~noble_amd64.deb
packaging/test-deb.sh ubuntu:22.04         # install, self-test, remove, purge and lintian in a clean container
```

Try a Python change on a machine that has the deb installed, without building one (no sudo; the installed app is
untouched):

```bash
packaging/dev-push.sh USER@HOST            # then on HOST: lynx-studio-dev, or "Lynx Studio (dev)" in the app menu
packaging/dev-push.sh USER@HOST --rigd     # also this machine's release rigd
```

The dev copy shows `<version>+dev.<commit>` at the bottom of the Settings menu and logs to `~/.local/share/lynx-studio-dev/app.log`;
`lynx-studio-dev --remove` deletes it. A change to rigpy, the packaged config or the dependencies still needs a deb.

Screenshots of the five steps: `tools/screenshots.py OUT_DIR RECORDING` (usage at the top of the file; simulated sensors, nothing is contacted).

```
app/         Lynx Studio desktop app (PySide6) and its tests
core/        Rust workspace: rig-proto, rig-rec, rig-sensors, rig-tools, rigd, rigpy
install/     helper, polkit, systemd, linuxptp config, launcher and desktop entry
packaging/   .deb build and test scripts
docs/        ui-guide.md, design.md, recording-format.md, brand/, screens/
ci/          build and install tests in clean containers
```

## License

Proprietary, Lynx Robotics Lab.
