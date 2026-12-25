"""The controls that float over a 3D view as one segmented box: a colour button, then 3D / Top / Side."""
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QButtonGroup, QPushButton

from .elements import set_icon
from .theme import T
from .viewport import PRESETS, PointViewport
from .widgets import div


class BoxedView(PointViewport):
    """A viewport whose controls are in `box`, a segmented track floating top left: Display options open under it."""
    box = None

    def show_panel(self):
        super().show_panel()
        self.panel.move(self.box.mapToGlobal(self.box.rect().bottomLeft()) + QPoint(0, 6))


def add_view_buttons(box, view, colour_menu, after=False):
    """Put the colour button (opening `colour_menu`) and the camera presets into `box` (from `segments`), after its own
    segments when `after`; float the box over `view`. Returns (colour button, presets group)."""
    box.setParent(view)
    box.setAttribute(Qt.WA_TranslucentBackground)
    colour_b = QPushButton()
    colour_b.setObjectName('mt')
    colour_b.setLayoutDirection(Qt.RightToLeft)  # the chevron after the words
    set_icon(colour_b, 'chevron-down', T['fg3'], 15)
    colour_b.setToolTip('What the point colours show, and the display options')
    colour_b.clicked.connect(colour_menu)

    def rule():
        box.row.addSpacing(6)
        box.row.addWidget(div(vertical=True))
        box.row.addSpacing(6)
    if after:
        rule()
    box.row.addWidget(colour_b)
    rule()
    presets = QButtonGroup(box)
    for i, name in enumerate(PRESETS):
        b = QPushButton(name)
        b.setObjectName('mt')
        b.setCheckable(True)
        b.setChecked(i == 0)
        b.clicked.connect(lambda _, n=name: view.set_preset(n))
        presets.addButton(b, i)
        box.row.addWidget(b)
    box.move(24, 8)
    view.box = box
    return colour_b, presets
