# Lynx Studio: plan

Lynx Recorder becomes **Lynx Studio**: the same recorder (Live, Sync, Replay, Calibrate) plus a **Design** workspace for
planning a sensor rig on a vehicle (fields of view, coverage, blind spots). Design is a hybrid of two tools, not a clone
of either:

- **fovlab** (fov.leodrive.ai/app, studied 2026-12-08 in headless Chrome);
- **our L200 rig viewer** (an in-house rig-design viewer, `rig_design`, three.js, with `rigsim_core` behind it).

Decisions were taken with the user on 2026-12-08 (below). **M1 shipped as Lynx Studio 1.0.0 on 2026-12-08** (repo renamed lynx-robotics-lab/lynx-studio); the field-laptop frame-rate check is the user's. M2 onwards are not started.

## 1. What the two tools have

| | fovlab | rig_design viewer |
|---|---|---|
| Vehicle | Parametric: length, width, height, ground clearance, wheelbase, wheel radius; car / van / bus; box / rounded / cylinder; vehicle, wheels, dimensions toggles | The adapted L200 mesh (CC-BY-4.0) with the real sensor meshes and the structure (crossbars, frame, mast), each part switchable |
| Sensors | Empty list + Add (a catalogue); drag **Move** snaps to the bodywork (15 cm, Alt ignores it), **Rotate** in place; Delete; undo / redo | Our rig's sensors; move / rotate gizmo (W / E, world or local axes, snap) or typed x y z yaw pitch roll; layouts; reset |
| Views | TOP, FRONT, LEFT (orthographic) + ISO 3D; maximise one (Esc back), link zoom, fit all, double-click fits a pane | One 3D view; camera tiles: look through each camera; camera pictures inside the frusta; test scene (buildings, cones, people) |
| Display | Grid cell size (fine to 25 m, heavy every 10 m, out to 200 m), FOV opacity, shaded volume, wireframe edges, optical axis, FOV below ground, merge overlaps; light / dark | Camera frusta, LiDAR vertical-FOV bands, 5 / 10 / 20 m rings, truck opacity, frustum / band length |
| Analysis | Sensor metrics panel; coverage panel with the gaps shaded in TOP | Occlusion coverage on a plane at an object height or on a wall: who covers it, the car's shadow per lidar, stereo-valid depth, the fused blind map; blind-area numbers (GPU approximation; the Embree evaluator is the reference) |
| Files | Presets, export / import | Export poses (JSON); `rig.yaml` |
| Brand / help | Splash (full-screen Leo Drive logo while loading), watermark (faint logo in TOP, "Hide the watermark"), first-use "Got it" tips, a shortcuts tab | — |
| Behind it | — | `rigsim_core` (Embree ray casting, coverage metrics), CMA-ES optimizer, build123d CAD + BOM |

Studied by opening both pages in headless Chrome (playwright-core), clicking through every tab and panel, and reading the
screenshots and the page text.

## 2. Decisions (2026-12-08)

| Topic | Decision |
|---|---|
| Scope | One app: the Recorder renamed Lynx Studio, Design beside Live / Sync / Replay / Calibrate |
| Rename | Everything, with a bridge: repo `lynx-recorder` → `lynx-studio` (GitHub redirects), apt package `lynx-studio` + transitional `lynx-recorder`, command `lynx-recorder` kept as an alias, settings moved from the old config folder. Recordings and their format unchanged (Forge keeps reading them) |
| Design tech | Qt WebEngine view + three.js, grown from the rig_design viewer's code; Python ↔ page over QWebChannel (files, catalogue, jobs). **Changed during M1:** Design runs in a window and process of its own (`lynx-studio --design`, the Design ↗ tab), because Qt WebEngine's default GPU start crashed its process on this lab PC (it works with Chromium's Vulkan backend); a crash there must never take the recording window with it. It falls back to software rendering when the GPU start fails |
| From rig_design | Occlusion coverage maps; camera views and pictures; real models (L200, sensor CAD, structure); optimizer + CAD / BOM |
| From fovlab | Four views; parametric vehicles; drag-to-place with snapping, undo / redo, presets, import / export; display options, coverage gaps, metrics, first-use tips, shortcuts |
| Vehicle CAD upload | glTF / GLB, STL / OBJ / PLY, STEP / IGES, FBX; guided alignment: units guessed from the size, forward / up guessed, shown against a 1 m grid and dimensions, fixed with axis buttons; ground and base_link (rear-axle centre) set by the user |
| Sensor catalogue | Our rig's sensors; common market sensors (datasheet values, source cited per entry); a custom-sensor editor (lidar: channels or vertical FOV, horizontal FOV, range; camera: FOV or intrinsics, resolution, stereo baseline); sensor CAD upload with the optical centre set by hand |
| Metrics | Blind area by object height (0.15 / 0.5 / 1.0 / 1.75 m) and nearest distance seen per direction; point density at 5 / 10 / 20 / 50 m per lidar and combined; overlap between sensors; stereo depth range and expected error |
| Heavy parts | Optimizer (Embree, CMA-ES) and CAD / BOM export (build123d, OpenCascade) in a Docker image `lynx-studio/rigsim`, built on first use (like Forge's mesh engine) |
| Files | One `.lynxrig` project file: a zip of `rig.json` (vehicle, sensors, poses in base_link, REP-103) + the uploaded meshes; exports: poses JSON / YAML, URDF |
| Plan ↔ real rig | Kept separate for now (no link to calibration or recordings) |
| Brand | Splash: the lynx mark + "Lynx Studio" on the app's dark background while the app starts, gone when it is ready. Watermark: a faint lynx mark + "Lynx Studio" in a corner of every 3D view and exported image, hideable in Settings. Forge gets the same pattern with its orange mark |
| Look | Studio's own dark violet theme (fovlab's layout ideas: tabs on the left, four views, bottom panels); White theme as the second |
| Hardware | Lab PC and field laptop: coverage on the GPU (coarser grid on the laptop), the optimizer on the lab PC |
| Vendor CAD | Ship the vendor sensor meshes as in rig_design (user's decision: the licences allow it); L200 mesh with its CC-BY-4.0 attribution in About and the README |

## 3. Architecture

```
lynx_studio/                     (was app/lynx_recorder; the package keeps a lynx_recorder shim for one release)
  main_window.py                 + Design in the navigation; splash; About (credits, licences)
  brand.py                       splash + watermark (one QPainter overlay for every QOpenGLWidget / exported image)
  design/
    page/                        the web app: src/*.js (from rig_design/web/src), built with esbuild into design.js
    bridge.py                    QWebChannel object: open / save .lynxrig, catalogue, import CAD, run jobs, screenshots
    rigfile.py                   .lynxrig read / write (zip: rig.json + meshes), JSON / YAML / URDF export
    catalogue/                   sensors.json (values + source per entry) + meshes (glb)
    importers.py                 CAD → glTF: trimesh (STL / OBJ / PLY / GLB), FBX through three.js, STEP / IGES through
                                 the rigsim image (OpenCascade)
    jobs.py                      optimizer / CAD-export runs in the lynx-studio/rigsim image (pattern of Forge's mesh.py)
  rigsim_image/                  Dockerfile + rigsim_core + optimize + cad (moved in from rig_design)
```

- **Page**: three.js, as now; the four views are four cameras on one renderer (scissor viewports); coverage stays the
  GPU cube-depth approximation, labelled as such, with the Embree evaluator in the rigsim image as the reference
  ("Check exactly" button).
- **Packaging**: adds `PySide6-Addons` (QtWebEngine; wheel 167 MB) to the venv: the .deb grows by a few hundred MB.
  three.js and the page are bundled; nothing is loaded from the internet at run time.
- **Rename bridge**: `lynx-studio` Provides / Replaces / Breaks `lynx-recorder (<< 1.0)`; a tiny `lynx-recorder` 1.0
  package that only depends on `lynx-studio` (removable later); `/usr/bin/lynx-recorder` → `lynx-studio`; on first run,
  `~/.config/lynx-recorder` is copied to `~/.config/lynx-studio`; the apt repository and its key stay where they are
  (the old URLs keep working through the GitHub redirect; the README shows the new ones).

## 4. Milestones

Each ends with tests passing, screenshots of the new screens checked, a version, and the user's go before publishing.

| # | Content | Exit |
|---|---|---|
| **M1** | Rename (repo, package, command, config, docs, Forge's mentions); splash + watermark in Studio **and Forge**; Design workspace with the rig_design viewer moved in: L200, our sensors, occlusion coverage + blind-area numbers, camera views, four views, move / rotate with snapping, undo / redo, `.lynxrig` save / open, poses export | `apt upgrade` on a machine with lynx-recorder 0.4.8 ends on lynx-studio 1.0 with its settings; Design reproduces rig_design's numbers for `rig_stacked.yaml` within its stated approximation; laptop frame rate measured |
| M2 | Vehicle CAD upload (glTF / GLB, STL / OBJ / PLY, FBX; STEP / IGES through the rigsim image) with guided alignment; parametric vehicles; sensor CAD upload | The L200 GLB, an STL and a STEP vehicle each imported, aligned and saved in a .lynxrig that reopens identically |
| M3 | Catalogue: common market sensors (sourced) + the custom-sensor editor; metrics: point density at distance, overlap between sensors, stereo depth range; display options and first-use tips | Every catalogue entry has a cited source; metrics checked against hand calculations for one lidar and the ZED |
| M4 | Optimizer and CAD / BOM export in the rigsim Docker image, from the Design workspace | The optimizer reproduces rig_design's optimized layout from its baseline; CAD export writes STEP + BOM |

## 5. Open items and risks

1. **QtWebEngine on the field laptop**: GPU / driver unknown here; measure the coverage frame rate there in M1 and
   lower the grid when needed. Software rendering works but is slow.
2. **STEP import** needs OpenCascade: in the rigsim image (Docker) to keep the app light.
3. **Market-sensor values** come from datasheets found online; any value without a source stays out.
4. **GitHub repo rename** changes the public URL (old links redirect); the apt `sources.list` users have keeps working
   through the redirect, to be tested in a clean container before the release.
5. **rig_design stays the source** for the optimizer and CAD code until M4 moves them; changes there are synced by hand
   until then.
