"""The ChArUco board dialog of the Calibrate screen."""
from dataclasses import asdict

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (QComboBox, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout, QLabel, QPushButton,
                               QSpinBox)

from ..theme import T
from ..widgets import H, L, V
from . import board


class BoardDialog(QDialog):
    """Edits the ChArUco board (size, dictionary, paper), previews it and saves a PDF at exact size. Save is enabled only for a spec that fits."""

    def __init__(self, parent, settings):
        super().__init__(parent)
        self.setObjectName('root')
        self.setWindowTitle('ChArUco board')
        self.setMinimumWidth(460)
        self.settings = settings
        sp = board.from_dict(settings.board)
        self.sx, self.sy = QSpinBox(), QSpinBox()
        for w, v in ((self.sx, sp.squares_x), (self.sy, sp.squares_y)):
            w.setRange(2, 30)
            w.setValue(v)
        self.square, self.marker, self.measured = QDoubleSpinBox(), QDoubleSpinBox(), QDoubleSpinBox()
        for w, v in ((self.square, sp.square_mm), (self.marker, sp.marker_mm), (self.measured, sp.measured_square_mm or 0)):
            w.setRange(0, 500)
            w.setDecimals(2)
            w.setSuffix(' mm')
            w.setValue(v)
        self.measured.setSpecialValueText('not measured')
        self.dict = QComboBox()
        self.dict.addItems(board.NAMES)
        self.dict.setCurrentText(sp.dictionary)
        self.paper = QComboBox()
        self.paper.addItems(board.PAPERS)
        self.paper.setCurrentText(settings.board_paper)
        self.default_b = QPushButton('Default for paper')
        self.default_b.setObjectName('outline')
        self.pdf_b = QPushButton('Save PDF…')
        self.pdf_b.setObjectName('outline')
        self.save = QPushButton('Save')
        self.save.setObjectName('primary')
        cancel = QPushButton('Cancel')
        cancel.setObjectName('outline')
        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setFixedHeight(250)
        self.err = L('', 'meta', color=T['warn'], wrap=True)
        grid = QGridLayout()
        for i, (label, w) in enumerate((('Squares X', self.sx), ('Squares Y', self.sy), ('Square', self.square), ('Marker', self.marker),
                                        ('Measured square', self.measured), ('Dictionary', self.dict), ('Paper (landscape)', self.paper))):
            w.setAccessibleName(label)
            grid.addWidget(L(label, 'meta'), i, 0)
            grid.addWidget(w, i, 1)
        grid.addWidget(self.default_b, 6, 2)
        grid.setColumnStretch(1, 1)
        self.setLayout(V(L('ChArUco board', 'h'), grid, self.preview, self.err,
                         L('Print at 100 % (no fit-to-page), measure the 100 mm bar and the squares, and enter the measured square.', 'body', wrap=True),
                         H(self.pdf_b, None, cancel, self.save), spacing=12, margins=(24, 22, 24, 20)))
        for w in (self.sx, self.sy, self.square, self.marker, self.measured):
            w.valueChanged.connect(self.check)
        self.dict.currentIndexChanged.connect(self.check)
        self.paper.currentIndexChanged.connect(self.check)
        self.default_b.clicked.connect(self.use_default)
        self.pdf_b.clicked.connect(self.save_pdf)
        self.save.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        self.check()

    def spec(self):
        return board.BoardSpec(self.sx.value(), self.sy.value(), self.square.value(), self.marker.value(), self.dict.currentText(),
                               self.measured.value() or None)

    def use_default(self):
        d = board.default_spec(self.paper.currentText())
        for w, v in ((self.sx, d.squares_x), (self.sy, d.squares_y), (self.square, d.square_mm), (self.marker, d.marker_mm)):
            w.setValue(v)
        self.dict.setCurrentText(d.dictionary)

    def check(self):
        sp, err = self.spec(), board.validate(self.spec(), self.paper.currentText())
        self.err.setText(err or '')
        for b in (self.save, self.pdf_b):
            b.setEnabled(err is None)
        if err:
            return self.preview.setPixmap(QPixmap())
        k = min(380 / (sp.squares_x * sp.square_mm), 240 / (sp.squares_y * sp.square_mm))
        g = board.render_png(sp, k)
        self.preview.setPixmap(QPixmap.fromImage(QImage(g.data, g.shape[1], g.shape[0], g.strides[0], QImage.Format_Grayscale8).copy()))

    def save_pdf(self):
        paper = self.paper.currentText()
        path, _ = QFileDialog.getSaveFileName(self, 'Save board PDF', f'charuco_{paper}.pdf', 'PDF (*.pdf)')
        if path:
            board.render_pdf(self.spec(), paper, path)

    def accept(self):
        self.settings.board = asdict(self.spec())
        self.settings.board_paper = self.paper.currentText()
        super().accept()
