# Product

<!-- impeccable:product-schema 1 -->

## Platform

desktop

Linux desktop app (PySide6/Qt UI over a Rust core), Ubuntu 22.04 and 24.04, x86_64. Not a web, iOS or Android surface.

## Users

- **The rig builder** (primary): builds, wires, calibrates, records and debugs the sensor rig, and knows the internals (PTP, extrinsics, packet formats).
- **Lynx Robotics Lab team members:** record sessions and check that the rig is healthy, without necessarily knowing the internals. They need the app to say clearly whether a recording is trustworthy and what to do when it is not.

## Product Purpose

Lynx Studio records raw, time-synced data from a multi-sensor rig for later SLAM and odometry work. The rig is a Hesai Pandar40P and a Livox Mid-360 (with IMU), two ZED 2i stereo cameras and an SBG Ellipse-D. The app connects to the sensors and keeps their clocks synced, with the PC as PTP master. It calibrates the sensors against each other (lidar↔lidar, camera↔lidar), records raw packets to disk and replays recordings.

Success means the recordings are complete and correctly timestamped, and the user never touches a terminal or downloads vendor drivers.

## Positioning

It replaces hand-run ROS scripts with one app that owns the whole rig. Clock sync has Fix buttons, calibration needs an explicit Accept, and the recorder runs as a separate process, so a UI crash does not lose data.

## Operating Context

- **Field use on a laptop:** outdoors on the rover or rig with the laptop (`mt-base`): a small screen, possible sunlight, short sessions under time pressure.
- **Robot-mounted:** the app can run on the robot's onboard PC, which is mostly unattended or viewed remotely.
- **Typical session:**
  1. Open the app; it starts `ptp4l`.
  2. Check Connect and Sync.
  3. Look at the cloud of both lidars and the cameras on Record.
  4. Record with a name.
  5. Inspect it on Review.
- **Calibration:** done occasionally, at the rig, against real scene features (the URC lander mock, the ChArUco board).

## Capabilities and Constraints

- **Screens,** five steps in the order of the work:
  - **Connect:** every sensor, its status and settings.
  - **Sync:** PTP, offsets, checks with Fix.
  - **Calibrate:** lidar to lidar, camera to lidar with a board, camera to lidar with depth.
  - **Record:** the view of both lidars, cameras, ZED points in 3D, IMU, the Record bar.
  - **Review:** library, timeline, stepping.
- **Anti-goals**, which count as failures even if everything else works:
  - losing or silently corrupting data;
  - a timestamp that looks trustworthy but isn't (an unsynced sensor shown as synced);
  - displaying a number the app cannot actually measure;
  - needing the user to download drivers or edit config files.
- **Every number has a real source.** Livox shows only synced or unsynced, frame skew comes from data, and loss counts are marked as estimated where they are.
- **Toolkit:** PySide 6.12 crashes on thousands of repeated `QPainterPath.lineTo` calls; draw plots with one `drawPolyline` or on the GPU.
- **Distribution:** an apt repository and debs. A dev copy can be pushed to a test machine with `packaging/dev-push.sh`.
- **Not yet built:** ROS bag export, SLAM in the app, and GPS + PPS as the master clock.

## Brand Commitments

- **Name and icons:** the name is Lynx Studio, by Lynx Robotics Lab. The logo is the lab's lynx, coloured like the point clouds, on a graphite tile with the red record dot (`docs/brand/lynx-studio-icon.svg`; the lab's own is `docs/brand/lynx-robotics-lab.svg`).
- **Current look:** flat Black and White themes, one solid near-black or near-white main button per screen, teal for data and keyboard focus, red fill only for recording, Geist fonts. The rules are in `docs/ui-guide.md`.
  - Rejected directions: a card dashboard (called "boring AI slop") and a lime accent.

## Evidence on Hand

- **Screenshots** of the five steps: `docs/screens/` (`tools/screenshots.py` takes them).
- **UI guide:** `docs/ui-guide.md`. The first look's prototype and screenshots stay in `docs/ui-spec/`.
- **Design and format specs:** `docs/design.md` and `docs/recording-format.md`.
- **Measured rig facts:** about 26 GB/hour of raw data; ZED image latency about 63 ms and depth latency about 80 ms on the laptop.
- **Absences:** there are no users outside the lab, no testimonials and no benchmarks against other tools. Do not invent them.

## Product Principles

1. **Trust over polish.** Show sync and data health honestly. Never show a number or state the app has not measured.
2. **Data safety first.** Recording survives UI crashes and closes; nothing destructive happens without an explicit choice.
3. **No terminal.** Every setup problem the app can detect gets a Fix action or a plain instruction in the app.
4. **Field-ready.** The status that matters (synced, recording, dropping) must be readable at a glance on a laptop in the field.
5. **Explicit acceptance.** Calibrations and settings changes take effect only when the user accepts them, with history kept.
