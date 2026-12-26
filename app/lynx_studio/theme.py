"""Design tokens and the app stylesheet, the "Steps" design: quiet greys, rounded corners, one teal.

`T` is the live token dict for the current mode; `use()` refills it in place, so modules that
imported `T` always see the current mode. Point colours (`hes`, `liv`) are per mode and can be
overridden by the user; overrides live in Settings.

Status has its own tokens: `ok` (passed, live), `warn` (needs attention), `bad` (failed, delete) and `rec` (recording).
`acc_line` / `data` (teal) is for focus and plots; never a state by colour alone.
"""
from PySide6.QtGui import QColor

from .fonts import MONO, SANS

MODES = {
    'Black': dict(void='#17191b', chrome='#212426', raised='#2c3032', line='#33383a', edge='#6b7678',
                  fg='#f3f2ee', fg2='#d5d6d3', fg3='#a9aeae', fg4='#6f7677',
                  acc_fill='#f3f2ee', acc_ink='#f3f2ee', acc_line='#6cc9b8', on_acc='#17191b',
                  ok='#7fd3a3', warn='#f2b95a', bad='#ff7a6e', rec='#ff7a6e', rec_fill='#d9322a', on_rec='#ffffff', data='#6cc9b8',
                  hes=(246, 231, 184), liv=(63, 181, 163), grid=(44, 48, 50), axes=('#f3f2ee', '#6cc9b8', '#6f7677'),
                  ramp=('#2b7a78', '#6cc9b8', '#f6e7b8')),  # the 'lynx' point gradient, low to high
    'White': dict(void='#f7f8f7', chrome='#ffffff', raised='#e7ebea', line='#d9dedd', edge='#7d8685',
                  fg='#17191b', fg2='#33393a', fg3='#566062', fg4='#98a09f',
                  acc_fill='#17191b', acc_ink='#17191b', acc_line='#1c7f74', on_acc='#ffffff',
                  ok='#1a7347', warn='#8a5600', bad='#b3261e', rec='#b3261e', rec_fill='#c9281f', on_rec='#ffffff', data='#1c7f74',
                  hes=(138, 86, 0), liv=(28, 127, 116), grid=(217, 222, 221), axes=('#17191b', '#1c7f74', '#98a09f'),
                  ramp=('#0f4f4a', '#1c7f74', '#8a5600')),
}
POINT_KEYS = ('hes', 'liv')
# point-colour swatches per mode (each readable on that mode's viewport background); the sensor defaults are among them
SWATCHES = {'Black': [('Cream', '#f6e7b8'), ('Teal', '#3fb5a3'), ('White', '#ececec'), ('Silver', '#8f8f8f'),
                      ('Ice', '#7fe3ff'), ('Mint', '#7ff2c0'), ('Coral', '#ff8f7a'), ('Rose', '#ff9ad5')],
            'White': [('Ochre', '#8a5600'), ('Teal', '#1c7f74'), ('Black', '#181818'), ('Graphite', '#6b6b6b'),
                      ('Violet', '#7c5cff'), ('Green', '#1a8f5a'), ('Brick', '#c2412d'), ('Magenta', '#c2338f')]}

# Studio only. What is drawn over a camera picture is the same in both themes, as the picture behind it is; so are the
# x, y, z axes of the orientation markers.
PICTURE = dict(ink='#ffffff', muted='#c2c2c2', faint='#898989', shade=(0, 0, 0), chip='rgba(0, 0, 0, 150)')
AXIS_XYZ = ('#ff5a4f', '#5ad17a', '#5a9bff')

T = dict(MODES['Black'])
T['mode'] = 'Black'


def to_hex(rgb):
    return '#%02x%02x%02x' % tuple(rgb)


def to_rgb(hexc):
    return tuple(int(hexc[k:k + 2], 16) for k in (1, 3, 5))


def use(mode, settings=None):
    """Make `mode` current: refill `T` from MODES plus the user's saved point colours for that mode."""
    T.clear()
    T.update(MODES[mode], mode=mode)
    if settings is not None:
        for key in POINT_KEYS:
            c = QColor(settings.point_color(mode, key) or '')
            if c.isValid():  # a corrupt ini value falls back to the theme default instead of crashing
                T[key] = (c.red(), c.green(), c.blue())
    return T


def _mix(a, b, k):
    """`k` of colour `a` over `b`, as hex (QSS has no opacity)."""
    return to_hex(tuple(round(x * k + y * (1 - k)) for x, y in zip(to_rgb(a), to_rgb(b))))


def _mark(name, color, path):
    """A small mark drawn in `color` for a sub-control (Qt stylesheets take an image file, not inline SVG)."""
    from pathlib import Path
    d = Path.home() / '.cache' / 'lynx-studio'
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{name}-{color.lstrip('#')}.svg"
    if not f.exists():
        f.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 14 14"><path d="{path}" fill="none" '
                     f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    return f.as_posix()


def qss(t=T):
    tick = _mark('tick', t['on_acc'], 'M3 7.4 5.8 10.2 11 4.4')
    down = _mark('down', t['fg3'], 'M3.5 5.2 7 8.8 10.5 5.2')
    up = _mark('up', t['fg3'], 'M3.5 8.8 7 5.2 10.5 8.8')
    hover_fill, down_fill, off_fill = (_mix(t['acc_fill'], t['void'], k) for k in (.9, .78, .42))
    shade = min(t['void'], t['fg'], key=lambda c: sum(to_rgb(c)))  # the darker: the white words stay readable
    rec_hover, rec_down = _mix(t['rec_fill'], shade, .9), _mix(t['rec_fill'], shade, .78)
    down_bg = _mix(t['fg'], t['raised'], .1)  # pressed: a step past hover, the border stays where it is
    return f"""
* {{ font-family: '{SANS}'; font-size: 14px; color: {t['fg']}; }}
#root, #header, #footer, #tabs, QDialog {{ background: {t['void']}; }}
#chrome {{ background: {t['chrome']}; }}
#depthpanel {{ background: {t['chrome']}; border-left: 1px solid {t['line']}; }}
QToolTip {{ background: {t['chrome']}; color: {t['fg']}; border: 1px solid {t['edge']}; padding: 5px 8px; font-size: 12px; }}
* {{ selection-background-color: {t['acc_fill']}; selection-color: {t['on_acc']}; }}  /* not the desktop's accent */

QLabel#word {{ font-size: 15px; font-weight: 600; }}
QLabel#status {{ font-size: 12px; color: {t['acc_ink']}; }}
QLabel#badge {{ font-size: 12px; font-weight: 600; color: {t['fg3']}; border: 1px solid {t['edge']}; border-radius: 10px;
               padding: 3px 10px; }}
QLabel#note {{ font-size: 12px; color: {t['fg2']}; }}
QLabel#meta {{ font-size: 12px; color: {t['fg3']}; }}
QLabel#metaw {{ font-size: 12px; color: {t['fg2']}; }}
QLabel#muted {{ color: {t['fg3']}; }}
QLabel#strong {{ font-weight: 600; }}
QLabel#h {{ font-size: 14px; font-weight: 600; }}
QLabel#rowname {{ font-size: 15px; font-weight: 600; }}
QLabel#cmd {{ font-family: '{MONO}'; font-size: 12px; color: {t['fg2']}; }}
QLabel#body {{ color: {t['fg2']}; }}
QLabel#bartitle {{ font-size: 16px; font-weight: 600; }}
QLabel#headline, QLabel#stateL {{ font-size: 22px; font-weight: 600; }}
QLabel#stateS {{ font-size: 12px; font-weight: 600; }}
QLabel#result {{ font-size: 18px; font-weight: 600; }}
QLabel#verdict {{ font-size: 20px; font-weight: 600; }}
QLabel#num {{ font-size: 20px; }}
QLabel#numL {{ font-size: 34px; }}
QLabel#numXL {{ font-size: 56px; }}
QFrame#div {{ background: {t['line']}; max-height: 1px; min-height: 1px; }}
QFrame#vdiv {{ background: {t['line']}; max-width: 1px; min-width: 1px; }}
QFrame#tile {{ background: {t['chrome']}; border: 1px solid {t['line']}; border-radius: 10px; }}
QFrame#notebox {{ background: {t['chrome']}; border-radius: 10px; }}
QFrame#checkrow {{ border: none; border-bottom: 1px solid {t['line']}; }}
QFrame#segs {{ background: {t['chrome']}; border: 1px solid {t['line']}; border-radius: 10px; }}
QFrame#pop {{ background: {t['chrome']}; border: none; }}
QFrame#float {{ background: {t['chrome']}; border: 1px solid {t['line']}; border-radius: 10px; }}

QPushButton {{ background: transparent; border: 1px solid {t['edge']}; border-radius: 9px; padding: 0 12px; min-height: 28px;
              font-weight: 500; }}
QPushButton:hover, QPushButton:checked {{ background: {t['raised']}; }}
QPushButton:pressed {{ background: {down_bg}; }}
QPushButton:disabled {{ color: {t['fg4']}; border-color: {t['line']}; background: transparent; }}
QPushButton:focus {{ border: 2px solid {t['acc_line']}; padding: 0 11px; min-height: 26px; }}
QPushButton[large="true"] {{ border-radius: 10px; padding: 0 16px; min-height: 34px; font-size: 15px; }}
QPushButton[large="true"]:focus {{ padding: 0 15px; min-height: 32px; }}
QPushButton#primary {{ background: {t['acc_fill']}; color: {t['on_acc']}; border-color: {t['acc_fill']}; font-weight: 600; }}
QPushButton#primary:hover {{ background: {hover_fill}; }}
QPushButton#primary:pressed {{ background: {down_fill}; }}
QPushButton#primary:focus {{ border-color: {t['acc_line']}; }}
QPushButton#primary:disabled {{ background: {off_fill}; border-color: {off_fill}; color: {t['on_acc']}; }}
QPushButton#rec {{ background: {t['rec_fill']}; color: {t['on_rec']}; border-color: {t['rec_fill']}; font-weight: 600; }}
QPushButton#rec:hover {{ background: {rec_hover}; }}
QPushButton#rec:pressed {{ background: {rec_down}; }}
QPushButton#rec:focus {{ border-color: {t['acc_line']}; }}
QPushButton#rec:disabled {{ background: transparent; color: {t['fg4']}; border-color: {t['line']}; }}
QPushButton#quiet {{ border-color: transparent; color: {t['fg3']}; }}
QPushButton#quiet:hover {{ color: {t['fg']}; }}
QPushButton#quiet:focus {{ border-color: {t['acc_line']}; }}
QPushButton#quiet:disabled {{ color: {t['fg4']}; }}
QPushButton#danger {{ color: {t['bad']}; }}
QPushButton#danger:focus {{ border-color: {t['acc_line']}; }}
QPushButton#danger:disabled {{ color: {t['fg4']}; }}
QPushButton#step, QPushButton#step:focus {{ background: transparent; border: none; padding: 0; min-height: 50px; }}
QPushButton#disc {{ border: 2px solid transparent; border-bottom: 1px solid {t['line']}; border-radius: 0; padding: 0;
                   min-height: 36px; }}
QPushButton#disc:hover, QPushButton#disc:checked {{ background: transparent; }}
QPushButton#disc:hover, QPushButton#disc:checked:hover {{ background: {t['chrome']}; }}
QPushButton#disc:pressed {{ background: {t['raised']}; }}
QPushButton#disc:focus {{ border: 2px solid {t['acc_line']}; border-radius: 9px; padding: 0; min-height: 35px; }}
QPushButton#mt, QPushButton#tab {{ background: transparent; border: 2px solid transparent; border-radius: 8px; padding: 0 8px;
                                  min-height: 22px; color: {t['fg3']}; font-size: 13px; }}
QPushButton#mt:hover, QPushButton#tab:hover {{ color: {t['fg']}; }}
QPushButton#mt:checked, QPushButton#tab:checked {{ color: {t['fg']}; background: {t['raised']}; }}
QPushButton#mt:pressed, QPushButton#tab:pressed {{ background: {down_bg}; }}
QPushButton#mt:disabled, QPushButton#tab:disabled {{ color: {t['fg4']}; }}
QPushButton#mt:focus, QPushButton#tab:focus {{ border-color: {t['acc_line']}; padding: 0 8px; min-height: 22px; }}
QPushButton#ib, QPushButton#legend, QPushButton#fb {{ background: transparent; border: 2px solid transparent; border-radius: 9px;
                                                     min-height: 0; padding: 2px; }}
QPushButton#ib:hover, QPushButton#legend:hover, QPushButton#fb:hover {{ background: {t['raised']}; }}
QPushButton#ib:focus, QPushButton#legend:focus, QPushButton#fb:focus {{ border-color: {t['acc_line']}; min-height: 0;
                                                                      padding: 2px; }}
QPushButton#ib:pressed, QPushButton#legend:pressed, QPushButton#fb:pressed {{ background: {down_bg}; }}
QPushButton#ib:disabled, QPushButton#legend:disabled {{ background: transparent; color: {t['fg4']}; }}
QPushButton#legend, QPushButton#fb {{ padding: 2px 8px; text-align: left; font-size: 12px; color: {t['fg2']}; }}
QPushButton#legend:focus, QPushButton#fb:focus {{ padding: 2px 8px; }}
QPushButton#fb:disabled {{ color: {t['fg4']}; }}
QPushButton#fb[rec="true"] {{ color: {t['rec']}; }}
QPushButton#fold, QPushButton#fold:focus {{ background: transparent; border: none; padding: 0; min-height: 0; }}
QPushButton#themeswitch, QPushButton#themeswitch:focus {{ background: transparent; border: none; padding: 0; min-height: 0; }}

QCheckBox {{ color: {t['fg']}; spacing: 8px; }}
QCheckBox:disabled {{ color: {t['fg4']}; }}
QCheckBox::indicator {{ width: 13px; height: 13px; border: 2px solid {t['edge']}; border-radius: 6px; background: {t['void']}; }}
QCheckBox::indicator:hover {{ border-color: {t['fg3']}; }}
QCheckBox::indicator:pressed {{ background: {t['raised']}; }}
QCheckBox::indicator:checked:pressed {{ background: {down_fill}; }}
QCheckBox::indicator:checked {{ background: {t['acc_fill']}; border-color: {t['acc_fill']}; image: url({tick}); }}
QCheckBox::indicator:focus {{ border-color: {t['acc_line']}; }}
QCheckBox::indicator:disabled {{ background: transparent; border-color: {t['line']}; }}
QCheckBox::indicator:checked:disabled {{ background: {t['fg4']}; border-color: {t['fg4']}; }}

QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{ background: {t['void']}; color: {t['fg']}; border: 1px solid {t['edge']};
    border-radius: 9px; padding: 0 10px; min-height: 28px; }}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{ border: 2px solid {t['acc_line']}; padding: 0 9px;
    min-height: 26px; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{ color: {t['fg4']}; border-color: {t['line']}; }}
QLineEdit:hover:!focus, QComboBox:hover:!focus, QSpinBox:hover:!focus, QDoubleSpinBox:hover:!focus {{ border-color: {t['fg3']}; }}
QComboBox:on {{ background: {t['raised']}; }}
QAbstractSpinBox::up-button:pressed, QAbstractSpinBox::down-button:pressed {{ background: {t['raised']}; }}
QAbstractSpinBox QLineEdit, QAbstractSpinBox QLineEdit:focus {{ background: transparent; border: none; padding: 0; min-height: 0; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{ subcontrol-origin: border; width: 22px; border: none;
                                                             background: transparent; }}
QAbstractSpinBox::up-button {{ subcontrol-position: top right; }}
QAbstractSpinBox::down-button {{ subcontrol-position: bottom right; }}
QAbstractSpinBox::up-arrow {{ image: url({up}); width: 12px; height: 12px; }}
QAbstractSpinBox::down-arrow {{ image: url({down}); width: 12px; height: 12px; }}
QDoubleSpinBox#pspin {{ padding: 0 4px; }}
QDoubleSpinBox#pspin::up-button, QDoubleSpinBox#pspin::down-button, QDoubleSpinBox#pspin::up-arrow,
QDoubleSpinBox#pspin::down-arrow {{ width: 0; image: none; }}
QComboBox {{ combobox-popup: 0; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: url({down}); width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{ background: {t['chrome']}; color: {t['fg']}; border: 1px solid {t['edge']}; padding: 4px;
    selection-background-color: {t['raised']}; selection-color: {t['fg']}; outline: none; }}
QPlainTextEdit {{ background: {t['void']}; color: {t['fg2']}; border: 1px solid {t['line']}; border-radius: 9px; padding: 4px;
                 font-family: '{MONO}'; font-size: 12px; }}
QPlainTextEdit:focus {{ border: 2px solid {t['acc_line']}; padding: 3px; }}

QListWidget, QTreeWidget {{ background: transparent; border: 2px solid transparent; border-radius: 10px; outline: none; }}
QListWidget:focus, QTreeWidget:focus {{ border-color: {t['acc_line']}; }}
QListWidget::item {{ border-radius: 9px; }}
QListWidget::item:selected {{ background: {t['raised']}; color: {t['fg']}; }}
QListWidget::item:hover:!selected {{ background: {t['chrome']}; }}
QTreeWidget, QTreeWidget::item {{ font-size: 12px; }}
QTreeWidget::item {{ padding: 4px 0; }}
QTreeWidget::item:selected {{ background: {t['raised']}; color: {t['fg']}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: transparent; color: {t['fg3']}; border: none; border-bottom: 1px solid {t['line']};
                       font-size: 12px; padding: 4px 2px; }}

QMenu {{ background: {t['chrome']}; border: 1px solid {t['edge']}; border-radius: 10px; padding: 4px; }}
QMenu::item {{ padding: 5px 24px 5px 10px; border-radius: 9px; color: {t['fg']}; }}
QMenu::item:selected {{ background: {t['raised']}; }}
QMenu::item:pressed {{ background: {down_bg}; }}
QMenu::item:disabled {{ color: {t['fg3']}; font-size: 12px; }}
QMenu::separator {{ height: 1px; background: {t['line']}; margin: 5px 6px; }}
QMenu::icon {{ padding-left: 8px; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 0; }}
QScrollBar::handle {{ background: {t['edge']}; border-radius: 4px; min-height: 30px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSlider::groove:horizontal {{ height: 6px; border-radius: 3px; background: {t['raised']}; }}
QSlider::sub-page:horizontal {{ background: {t['acc_fill']}; border-radius: 3px; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -6px 0; border: 2px solid {t['acc_fill']}; border-radius: 9px;
                             background: {t['acc_fill']}; }}
QSlider::handle:horizontal:hover {{ background: {hover_fill}; }}
QSlider::handle:horizontal:pressed {{ background: {down_fill}; }}
QSlider::handle:horizontal:focus {{ border-color: {t['acc_line']}; }}
QSlider::handle:horizontal:disabled {{ background: {t['fg4']}; border-color: {t['fg4']}; }}
QProgressBar {{ background: {t['raised']}; border: none; border-radius: 2px; }}
QProgressBar::chunk {{ background: {t['acc_fill']}; border-radius: 2px; }}
QRadioButton#choice {{ border: 1px solid {t['edge']}; border-radius: 10px; padding: 8px 8px; spacing: 8px; color: {t['fg']}; }}
QRadioButton#choice:hover {{ background: {t['chrome']}; }}
QRadioButton#choice:pressed {{ background: {t['raised']}; }}
QRadioButton#choice:checked {{ border: 2px solid {t['fg3']}; padding: 7px 7px; }}
QRadioButton#choice:focus {{ border: 2px solid {t['acc_line']}; padding: 7px 7px; }}
QRadioButton#choice:disabled {{ color: {t['fg4']}; border-color: {t['line']}; }}
QRadioButton#choice::indicator {{ width: 14px; height: 14px; border: 2px solid {t['edge']}; border-radius: 9px;
                                background: {t['void']}; subcontrol-position: left top; }}  /* by the first line */
QRadioButton#choice::indicator:checked {{ width: 8px; height: 8px; border: 5px solid {t['acc_fill']}; }}
QRadioButton#choice::indicator:disabled {{ border-color: {t['line']}; }}
"""
