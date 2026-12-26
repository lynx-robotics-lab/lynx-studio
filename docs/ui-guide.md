# Lynx UI guide

For anyone, person or AI agent, who changes the screens of **Lynx Studio** or **Lynx Forge**. Both apps share one look and one set of elements. Read "The short version" before any change; use the rest as reference.

Everything except "Lynx Studio" and what follows it up to "Logos" is the common part: keep it the same, word for word, in both apps' copies, unless a sentence is only true of one app.

## The short version
1. **The steps are the navigation.** A new feature belongs inside a step, not in a new tab.
2. **One main action per screen**, bottom right, solid. Everything else is outlined, plain text, or in a menu.
3. **The data is the picture.** The 3D view gets the space. Controls float over a corner or sit in one side pane.
4. **Only show what was measured.** If the app doesn't know, it says "Unknown" or "Not yet". Never a guess, never a sample value.
5. **Say it in plain words,** in sentence case. The technical term may follow in the details.
6. **Status is an icon plus words.** Colour only helps.
7. **Use the shared elements and tokens.** No hex colours in a screen file, and no new font sizes or radii.
8. **Look at it.** Take screenshots in dark and light at 1600x1000 and 1280x720 before you call it done.

![Studio's Review: header, step tiles, 3D view with its controls, side pane, action bar](screens/review.png)

## A screen
```
header       42   logo, app name, status, theme, settings
steps        50   one tile per step, 8 apart; click any, any time
content           3D view or list                  | side pane 320 (300 under 1400 wide), folds
action bar   56   title and one line of why        |  quiet  outline  MAIN
```
Side margin 16. Spacing comes in 4, 6, 8, 12, 16, 20, 32. Keep it compact: the data gets the room, not the controls. A side pane that can be taller than the window goes in `scrolled(...)`.

The bar's title says **where things stand** ("Ready to record"); the line under it says **what that means or what to do** ("Name it, press Record, then walk your route."). A disabled main button always has its reason there.

## Colour
Take colours from `theme.T[...]` by their job, not their looks. Black is the dark mode, White the light one.

| Token | Black | White | Job |
|---|---|---|---|
| `void` | #17191b | #f7f8f7 | window, 3D background, fields |
| `chrome` | #212426 | #ffffff | tiles, notes, floating panels |
| `raised` | #2c3032 | #e7ebea | hover, selected, slider track |
| `line` | #33383a | #d9dedd | hairlines (decoration only) |
| `edge` | #6b7678 | #7d8685 | control borders |
| `fg` | #f3f2ee | #17191b | text |
| `fg2` | #d5d6d3 | #33393a | secondary text on controls |
| `fg3` | #a9aeae | #566062 | muted text |
| `fg4` | #6f7677 | #98a09f | disabled only, never text people must read |
| `acc_fill` + `on_acc` | #f3f2ee + #17191b | #17191b + #ffffff | main button, checked box, slider fill |
| `acc_ink` | #f3f2ee | #17191b | default icon ink |
| `acc_line`, `data` | #6cc9b8 | #1c7f74 | keyboard focus, plots |
| `ok` | #7fd3a3 | #1a7347 | passed |
| `warn` | #f2b95a | #8a5600 | needs a fix |
| `bad` | #ff7a6e | #b3261e | failed, delete |
| `rec` | #ff7a6e | #b3261e | **recording**: red text and icons |
| `rec_fill` + `on_rec` | #d9322a + #ffffff | #c9281f + #ffffff | **recording**: button and tile |

`hes`, `liv`, `grid`, `axes` and `ramp` colour the 3D views. Teal is for data and focus, not a button colour. Red fill means recording and nothing else. Points are coloured by height, dark to light, so floors, furniture and walls separate; when the sensors are compared, each has its own colour.

Contrast: text at least 4.5:1, control borders and focus at least 3:1, in both modes.

## Type and shape
Geist: body 14, meta and notes 12, section heading 14 semibold, bar title 16 semibold, headline 22 semibold (one per screen). Geist Mono only for commands, paths and code. Numbers that change or line up use tabular digits (`widgets.tabular`).

Sizes and corners come from theme roles. A few painted and rich-text ones remain in screen files: add no new ones.

Corners: large button, step tile, list row, note, menu and floating box 10; button, field and combo 9; segment 8 in a 10 track; menu item 9; checkbox 6. Buttons and fields are 30 high, the main button 36, and nothing that is clicked is under 24. No shadows, decorative gradients or glow; layers are told apart by `void`, `chrome` and `raised`.

## Which element
| Need | Use | Not |
|---|---|---|
| The one main action | `btn(..., 'primary', large=True)` in an `ActionBar` | two solid buttons |
| Another action | `btn(...)`, or `btn(..., 'quiet')` | a coloured button |
| Delete | `btn(..., 'danger')` **and an Undo** | "Are you sure?" on its own |
| Pick one of 2 to 4, names say enough | `segments(...)` | radio buttons in a row |
| Pick one of 2 or 3 that each need a line of explanation | `choice(name, sub)` tiles side by side (Indoor, Outdoor) | a combo that hides what they mean |
| Pick one of many | combo box, label above | a long button row |
| On or off | checkbox with its words | a lone icon |
| A list of results | `check_row(...)` | cards or number tiles |
| A row that leads somewhere | `ClickRow(..., chevron=True)` | a button in a row |
| A problem or consequence | `note(state, title, text)` | a pop-up |
| Rare or technical detail | `disclosure(title, widget)` | a second panel |
| The verdict of a step | `HeadLine(state, title, sub)` | a dialog |

States of a row, note or headline: `ok`, `warn`, `bad`, `off` (not used), `same` (unchanged), `info` (just so), `none` (no icon). Step tiles: `todo`, `done`, `warn`, `live`.

The examples below run as written after these lines:

```python
from PySide6.QtWidgets import QButtonGroup, QLabel, QWidget
from lynx_studio.elements import (ActionBar, ClickRow, HeadLine, StepBar, btn, check_row, choice, disclosure, note,
                                  segments)
from lynx_studio.widgets import L, V, ibtn, popup_menu, scrolled
```
(In Forge the same names come from `lynx_forge.ui.elements` and `lynx_forge.ui.widgets`.)

**Button** `btn(text, kind='', icon_name=None, tip='', large=False)`; kind is `''`, `'primary'`, `'rec'`, `'quiet'` or `'danger'`.
```python
go = btn('Continue to Sync', 'primary', large=True)
export = btn('Export', icon_name='download', tip='Save a copy for other tools')
```
**Icon button** `ibtn(name, tip='', size=18, color=None)`; the tip is also its accessible name. `name` is a file in the app's `assets/icons`.
```python
gear = ibtn('settings', 'Settings')
gear.clicked.connect(lambda: None)
```
**Action bar** `ActionBar()`, then `set_text(title, sub='')` and `add(*buttons)`: quiet ones first, the main one last.
```python
bar = ActionBar()
bar.set_text('Ready to record', 'Name it, press Record, then walk your route.')
bar.add(btn('Stop sensors', 'quiet', large=True), btn('Record', 'rec', large=True))
```
**One gesture, one action.** `elements.guard(widget)` swallows a second click (press and release) in the same place within the double-click time, and the repeats of a held Enter or Space, so a button or a row that appears or slides under the pointer is not acted on by accident. The time starts at a click that was let through; events without a time are never swallowed. `btn`, `ActionBar`, `StepBar`, `ClickRow` and `disclosure` already use it. A list that can move under a button does too, on its viewport (`guard(list.viewport())`). A widget meant to be clicked quickly, or harmless to click twice (previous and next), sets the property `repeats`: a second click on itself then passes.

**Step bar** `StepBar(names, ids)`; `set_step(step_id, state, sub)`; connect `group.idClicked`.
```python
steps = StepBar(['Record', 'Review'], [0, 1])
steps.set_step(0, 'todo', 'Ready')
```
**Check row** `check_row(state, label, value='', sub='')`; later `row.set(state, value, sub=None)`.
```python
row = check_row('ok', 'Lost data', 'None')
row.set('warn', '12 gaps', 'The longest is 2 s')
```
**Clickable row** `ClickRow(state, label, value='', sub='', chevron=False)`; `clicked` on click, Enter or Space.
```python
align = ClickRow('ok', 'Lidar alignment', 'Improved', chevron=True)
align.clicked.connect(lambda: None)
```
**Segments** `segments(names, checked=0, cb=None, disabled=())`; `cb(index)` on click, the button group is `w.group`.
```python
which = segments(['Both', 'Hesai', 'Livox'], cb=lambda i: None)
which.group.button(2).setEnabled(False)
```
**Choice tile** `choice(name, sub)`: a radio button drawn as a two-line tile. Group the tiles so one is picked.
```python
indoor, outdoor = choice('Indoor', 'Rooms and corridors'), choice('Outdoor', 'Streets and fields')
places = QButtonGroup()
places.addButton(indoor, 0)
places.addButton(outdoor, 1)
indoor.setChecked(True)
```
**Note** `note(state, title, text)`.
```python
problem = note('warn', 'The left camera stopped', 'Check its cable, then press Look again.')
problem.set('ok', 'The camera is back', '')
```
**Side pane** `SidePane(pane, words, settings, key)`: every pane beside a 3D view or list goes in one, so it can be folded away with the strip on its edge or F9. What the user chose is kept under `key`; `words` names it in the tooltip ("Hide the results"). When a form or result opens inside it, call `set_open(True)`: never leave something waiting in a folded pane.

**Disclosure** `disclosure(title, widget)`; `set_open(on)`, `set_title(title)`.
```python
more = disclosure('Details', QLabel('Serial number, driver, log'))
more.set_open(True)
```
**Headline** `HeadLine(state='none', title='', sub='')`; `set(state, title, sub='')`.
```python
verdict = HeadLine('ok', 'Clocks are in sync', 'Timestamps line up in a recording.')
verdict.set('warn', "The sensors' clocks aren't in sync", 'The recording is marked unsynced.')
```
**Also in `widgets.py`:** `L(text, role)` for labels (roles `h`, `meta`, `muted`, `note`, ...), `H(...)` and `V(...)` layouts (`None` stretches), `ElidedLabel` for names that may be long, `scrolled(widget)`, `popup_menu(parent)` for rounded menus.
```python
side = scrolled(V(L('Recordings', 'h'), L('None yet.', 'muted')))
menu = popup_menu(side)
menu.addAction('Display options…')
```

Give every control rest, hover, pressed, keyboard focus and disabled looks, and let none of them move the layout.

## Words
| Write | Not |
|---|---|
| Lidar alignment | Extrinsics |
| Out of date | Stale |
| Checking… | Checking... / PLEASE WAIT |
| The left camera stopped. Check its cable, then press Look again. | ZED error 12 |

- A button names what happens: "Use the new one".
- An error says what happened and what to do next. Put the raw message under "Details".
- Digits for numbers, a non-breaking space before the unit, dates as "5 Dec 2026".
- No ALL CAPS, no em dashes, no "·" between facts.

## Every screen needs these states
Nothing yet (one headline, one sentence, one button), working (what it is doing, real progress if known, Cancel if possible), done, problem (words plus a fix), and unavailable (why). Long names are cut and show in full in a tooltip.

## Keyboard and access
Tab has to reach every control, in reading order, with a visible ring. Icon-only buttons have a tooltip and an accessible name; a field, combo, number box or tick box without its own words has an accessible name. A custom row that can be clicked must be a button to screen readers (`ClickRow` does it). No decorative animation.

New work: anything done by dragging or clicking in a picture or a 3D view also has a button or key. Older things that don't yet are listed in each app's own part.

## Shared code
`elements.py`, `widgets.py`, `theme.py` and `pointstyle.py` are meant to be the same code in both apps (Forge: `lynx_forge/ui/`, Studio: `app/lynx_studio/`, in two repositories). Change a shared function, class, token or style rule in one, and copy it to the other in the same piece of work. An app may hold extra items the other does not need; diff the two files and see that every difference is one of those. `elements.py` imports only `theme`, `icons`, `fonts` and `widgets`, so it can be copied whole (with the icons it names).

## Qt traps found in this work
- PySide6 6.12 crashes on thousands of `QPainterPath.lineTo`. Draw lines with `widgets.polyline`.
- Qt's SVG renderer ignores `clip-path`, filters and CSS. Keep icons to plain shapes and gradients.
- Stylesheets have no shadows or letter spacing. Set them on the font or paint them.
- A menu's rounded corners are filled in by its window unless it comes from `popup_menu`.
- A label asks for its whole text's width. Use `ElidedLabel` or word wrap; `window.minimumSizeHint().width()` must stay at or under 1280 (the field laptop is 1366 wide).
- A widget never added to a layout or given a parent is not deleted with its screen, and a lambda connected to it keeps the whole screen alive. Give it a parent.
- A theme change rebuilds every screen. Keep state on the window or in files, and never touch a widget after something that may have rebuilt it (a menu's `exec()`).
- A thread's result can arrive late: the user has picked something else or left the page. Check it still belongs to what is on show before drawing it (an id or a generation counter). Threads report with signals, never by touching widgets.
- A timer that polls must stay cheap.
- Offscreen Qt draws no OpenGL. Take screenshots on a virtual X display.

## Lynx Studio
Steps: Connect, Sync, Calibrate, Record, Review (Ctrl+1 to Ctrl+5). Settings is the gear in the header; "Design a sensor rig…" (Ctrl+6) opens a window of its own, a web page in `lynx_studio/design/`, which this guide does not cover. The code is under `app/lynx_studio/`, the window in `main_window.py`.

| Step | Screen | Main button |
|---|---|---|
| Connect | `devices/screen.py` | Continue to Sync |
| Sync | `sync/screen.py` | the fix or command for what is wrong; else Continue to Calibrate |
| Calibrate | `calib/screen.py` (Lidars), `camera_page.py` (Camera, board), `scene_page.py` (Camera, depth) | the next move: Start calibration, Capture, Solve, Use the new one, Use it |
| Record | `live/screen.py` | Record, then Stop and save |
| Review | `replay/screen.py` | Record another; Go to Record when no recording is open |

Two screens show two filled buttons, both on purpose. Record with the sensors stopped has "Start sensors" beside the red "Record" (Record starts the sensors too). Review has its Play button filled beside "Record another".

### Status words
- **One rule for "ready":** `ready()` in `live/screen.py`. Every selected lidar is heard from and locked, and the shared clock runs; with no lidar selected, the shared clock alone decides. The header, the step tiles, Sync and the Record bar all use it. Don't write a second rule.
- **A stopped shared clock is not forgotten beside a recording.** An answer about `ptp4l` older than `progress.STALE_PROBE_S` is otherwise not shown as current. While a recording runs, "not running" stays until a newer answer replaces it, and Sync looks for `ptp4l` on this computer every `REPROBE_S`, on show or not. The full probe (it asks the Hesai over HTTP) never runs beside a hidden recording.
- **Never "saved" without proof.** `replay/library.py`'s `session_saved` reads `session.json`: an end time, a clean stop reason and no failed write. It says nothing about camera files, so after a recording with cameras stops by itself the bar says "Check the camera files in Review."
- **A recording rigd stopped itself** (disk full) is complete up to there and is offered to Lynx Forge; Review says "It stopped early: the disk was full." first (`STOPPED_EARLY` in `replay/library.py`). The search takes a space or an underscore for the same thing, and finds the folder's name too.
- **Sync, live:** "Clocks are in sync", "The sensors' clocks aren't in sync", "Shared clock not running". A recording made out of sync is allowed and marked unsynced, and the app says so before and during it.
- **Sync, a finished recording:** "Clocks matched at the end", or "part of the time" (`WORDS` in `replay/library.py`). It never claims more than the sensors' final state.
- The Livox reports only whether it is synced: never show an offset for it.

### The Record bar
The bar holds the recording's name, "Start sensors" / "Stop sensors" and the big button. While recording it shows the time, the size so far and the room left, and the sensor button and name field are hidden. The big button and Ctrl+R do nothing for the first second of a recording, so that a double click can't stop it, and for the second after one ends, so that a click meant to stop it can't start the next (`STOP_GUARD_S`). Ctrl+R records and stops from any screen while the sensors run.

What was running is remembered: sensors or a recording that die "stopped", they did not "fail to start", and a recording that something outside the window ended cleanly is said to have ended ("The recording ended. It is in Review.").

### The timeline
`replay/timeline.py`: a clock lane, one strip per stream with its dropouts, the playhead and a legend. Click or drag to seek; Page Up and Page Down move a tenth of the recording when it has the focus. On Review, Space plays, Left and Right step a frame, Home and End jump to the ends. Calibrate shows the same timeline to choose the still part, with a band over the seconds it reads.

### Calibration words
The result is offered, never applied: "Use the new one" or "Keep the old one" (lidars), "Use it" or "Discard it" (cameras). The headline compares the share of matching points as the rows show it; the words never decide whether the new result can be used. When the new one is worse, or the attempts disagree, the filled button is "Keep the old one".

### Mouse only, for now
Orbiting, panning and zooming the 3D views (the view presets have buttons), measuring by clicking on a camera picture, and giving one camera the whole strip on Record by double-clicking it.

### Sizes of its own
The Sync checks pane is 380 wide (320 under 1400), Record's Options 330 (300), Review's recordings 320 (290) and the IMU pane 300. Colours painted on camera pictures (`PICTURE`) and the X, Y, Z axis colours (`AXIS_XYZ`) are in `theme.py`, outside the two modes. `calib/board.py` is a printed page: black ink, sizes in millimetres.

### Add a screen or a step
The stack is `TABS` in `main_window.py` (0 Record, 1 Review, 2 Calibrate, 3 Sync, 4 Connect) and the tiles are `STEPS`. Tests and the screens use these numbers, so add at the end rather than renumber. A screen is a `QWidget` that takes the window and lays out its content over an `ActionBar`:
```python
class NotesScreen(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.head, self.actions = win, HeadLine(), ActionBar()
        self.done_b = btn('Done', 'primary', large=True)
        self.actions.add(self.done_b)
        self.setLayout(V(V(self.head, margins=(16, 8, 16, 0)), None, self.actions, spacing=0, margins=(0, 0, 0, 0)))

    def showEvent(self, e):
        super().showEvent(e)
        self.head.set('none', 'No notes yet', 'Write the first one.')
        self.actions.set_text('Notes', 'Kept with the settings.')
```
Then:
1. Add it to `TABS` and give the new step its `(index, name)` in `STEPS`.
2. Write what its tile says in `progress.py`, a function returning `(state, line)` with the state `todo`, `done`, `warn` or `live`, such as `def notes(): return 'todo', 'No notes yet'` (cheap reads only).
3. Add `(index, progress.notes())` to the list in `refresh_steps` (`main_window.py`, run every second). The list is written out there: a step missing from it has an empty tile.
4. The step keys follow `STEPS`, and Design takes the one after them: change the "Ctrl+6" written in its tooltip and menu item (`main_window.py`).

A theme change builds every screen again, so anything to keep lives on the window (`rigd`, `tap`, `replay_player`, `calib_state`) or in `settings`. Then add tests.

A new feature inside a step usually needs no screen: a row, a disclosure or a menu item is enough.

### Tests and screenshots
One test file per process, from `app/`, under a virtual X display (the offscreen platform stalls):
```bash
xvfb-run -a -s "-screen 0 1700x1100x24" env QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 \
    .venv/bin/python -m pytest -q tests/test_ui_rules.py
```
`tests/test_ui_rules.py` checks token contrast, colours spelled out (hex, `rgb()`, `QColor`) outside `theme.py`, `brand.py` and `pointstyle.py`, sizes and corners, unnamed buttons and fields, ALL-CAPS words, dashes in visible text, one filled button per screen state (red counts as filled) and this guide's colour table, the screens in both themes; each failure says what to do.

```bash
xvfb-run -a -s "-screen 0 1700x1100x24" env QT_QPA_PLATFORM=xcb LIBGL_ALWAYS_SOFTWARE=1 \
    .venv/bin/python ../tools/screenshots.py /tmp/shots path/to/a/recording
.venv/bin/python ../tools/screenshots.py --help     # --size, --theme, --steps
```
It takes the five steps in both themes, with simulated sensors and temporary settings, and only reads the recording.

Opening a recording rebuilds missing or stale `.idx` files and writes them into its folder. This holds for anything that opens a recording for tests or pictures: open a folder of your own with a link to each file (as `mirror` in `tools/screenshots.py` does), or a copy, never the recording itself.

## Logos
The lab's lynx, coloured like the point clouds. Studio: graphite tile with the red record dot. Forge: teal tile with the route line. Don't recolour or stretch them, or put one app's badge on the other. Use at 16 px or larger.

## Before you finish (review checklist)
- [ ] One main action; its disabled state explains itself
- [ ] No feature or piece of information was lost
- [ ] Every number comes from a real source; unknowns say so
- [ ] No hex, font size or radius added to a screen file
- [ ] Empty, working, done, problem and unavailable states looked at
- [ ] Tab through it; focus is visible
- [ ] Screenshots in dark and light, 1600x1000 and 1280x720, looked at
- [ ] Shared element changed? The other app has it too
- [ ] Tests pass

## If you are an AI agent
- Read this file, then the screen's code and its tests, before editing. Match this look; don't invent a new one.
- Change UI files only, unless the task says otherwise. If a screen needs data that isn't there, say so instead of faking it.
- Keep the attribute names that tests and other modules use. Change a test only where it checks wording or colour, and say which. Never weaken a behaviour check.
- Never test on real recordings or workspaces: copy first. Don't write into a recording, ever.
- Look at your own screenshots. Passing tests don't show overlap or cut-off text.
- Report what you did not check.
