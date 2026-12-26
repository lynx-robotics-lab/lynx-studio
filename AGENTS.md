# Lynx Studio

A Linux desktop app (PySide6 over a Rust core) that records a lidar rig: a Hesai Pandar40P, a Livox Mid-360, ZED 2i cameras and an SBG. Five steps: Connect, Sync, Calibrate, Record, Review.

`app/lynx_studio/` is the window and screens, `app/tests/` its tests, `core/` the recorder (`rigd`) and formats, `install/`, `packaging/`, `tools/`, `docs/`.

## Before you change a screen
- Read [`docs/ui-guide.md`](docs/ui-guide.md).
- `elements.py`, `widgets.py`, `theme.py` and `pointstyle.py` are shared with Lynx Forge: keep them in step.
- A UI change never changes the recorder, file formats, settings keys or command lines.

## Run the tests
One test file per process, from `app/`, under a virtual X display (the offscreen platform stalls). `scripts/dev-setup.sh` makes `app/.venv`.
```bash
xvfb-run -a -s "-screen 0 1700x1100x24" env QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 \
    .venv/bin/python -m pytest -q tests/test_ui_rules.py
```
`cargo test --workspace` in `core/` for the Rust tests. Screenshots: `tools/screenshots.py`, usage at the top of the file.

## Never touch while testing
- **Sensors and their network:** no lidar, camera or serial port; nothing to 192.168.1.x. The tests replay a generated capture and fail on such traffic; do the same in a script (`tools/screenshots.py` shows how).
- **The clock and the system:** no `ptp4l`, `pkexec` or `sudo`. With `LYNX_TESTING=1` the app never runs the installed root helper.
- **Real settings:** point `XDG_CONFIG_HOME` and `XDG_RUNTIME_DIR` at temporary folders, never `~/.config/lynx-studio`.
- **Recordings:** read only. Opening one rebuilds missing or stale `.idx` files inside it, so copy it, or link its files into a folder of your own (`mirror` in `tools/screenshots.py`), before you open it.
