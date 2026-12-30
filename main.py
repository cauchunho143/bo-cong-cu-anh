"""Bộ Công Cụ Ảnh: crop trang phục, đổi sang JPG, lật ảnh và video."""
import os
import sys
import threading

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QProgressBar,
                               QPushButton, QTabWidget, QVBoxLayout, QWidget)

import updater
from common import app_dir, resource, settings
from crop_tab import CropTab
from flip_tab import FlipTab
from jpg_tab import JpgTab

NAME = "Bộ Công Cụ Ảnh"
STYLE = """
* { font-family: 'Segoe UI'; font-size: 14px; }
QMainWindow, QTabWidget, CropTab, JpgTab, FlipTab, QMessageBox, ApplyWindow { background: #f4f3f0; }
QLabel, QCheckBox { color: #2b2a27; background: transparent; }
QLabel#hint { color: #6d6a63; }
QLabel#drop { color: #6d6a63; background: white; border: 2px dashed #b4b0a6; border-radius: 12px; }
QTabWidget::pane { border: none; border-top: 1px solid #d9d6cf; }
QTabBar::tab { color: #6d6a63; padding: 12px 22px; border: none; border-bottom: 3px solid transparent; }
QTabBar::tab:selected { color: #0f5c50; border-bottom-color: #1f6f5c; }
QTabBar::tab:hover:!selected { color: #2b2a27; }
QListWidget, QTreeWidget { background: white; border: 1px solid #d9d6cf; border-radius: 8px; padding: 6px; color: #2b2a27; }
QListWidget::item { padding: 6px; border-radius: 6px; }
QTreeWidget::item { padding: 5px 4px; }
QListWidget::item:selected, QTreeWidget::item:selected { background: #dcebe6; color: #14342b; }
QHeaderView::section { background: white; color: #6d6a63; border: none; border-bottom: 1px solid #d9d6cf; padding: 6px; }
QPushButton { background: white; color: #2b2a27; border: 1px solid #cfcbc2; border-radius: 8px; padding: 8px 14px; }
QPushButton:hover { border-color: #1f6f5c; }
QPushButton:focus { border: 2px solid #1f6f5c; padding: 7px 13px; }
QPushButton:disabled { color: #a5a29a; }
QPushButton[mode="true"] { text-align: left; padding: 12px 16px; }
QPushButton[mode="true"]:checked { background: #dcebe6; border: 2px solid #1f6f5c; color: #14342b; font-weight: 600; }
QPushButton#go { background: #1f6f5c; color: white; border: none; font-weight: 600; padding: 11px 22px; }
QPushButton#go:hover { background: #185a4a; }
QPushButton#go:disabled { background: #b9c9c4; }
QComboBox, QLineEdit { background: white; color: #2b2a27; border: 1px solid #cfcbc2; border-radius: 6px; padding: 6px 10px; }
QComboBox::drop-down { border: none; width: 26px; }
QComboBox::down-arrow { image: url(UI/down.png); width: 14px; height: 14px; }
QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid #8d897f; border-radius: 4px; background: white; }
QCheckBox::indicator:hover { border-color: #1f6f5c; }
QCheckBox::indicator:checked { background: #1f6f5c; border-color: #1f6f5c; image: url(UI/check.png); }
QSlider::groove:horizontal { height: 4px; background: #d9d6cf; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #1f6f5c; border-radius: 2px; }
QSlider::handle:horizontal { width: 16px; margin: -6px 0; border-radius: 8px; background: #1f6f5c; }
QComboBox QAbstractItemView { background: white; color: #2b2a27; selection-background-color: #dcebe6; selection-color: #14342b; }
QProgressBar { background: #e2dfd8; border: none; border-radius: 3px; max-height: 6px; }
QProgressBar::chunk { background: #1f6f5c; border-radius: 3px; }
"""


class Signals(QObject):
    update = Signal(object, object, bool)  # bản mới | None, lỗi | None, người dùng tự bấm
    progress = Signal(int)
    ready = Signal(object, object)  # exe mới | None, lỗi | None
    applied = Signal(object)  # lỗi | None


class Window(QMainWindow):
    def __init__(self, just_updated=False):
        super().__init__()
        self.just_updated = just_updated
        self.setWindowTitle(f"{NAME} {updater.VERSION}")
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1120, screen.width() - 40), min(820, screen.height() - 60))  # chừa thanh tiêu đề
        self.tabs = QTabWidget()
        self.crop, self.jpg, self.flip = CropTab(), JpgTab(), FlipTab()
        for tab, name in ((self.crop, "Crop trang phục"), (self.jpg, "Đổi sang JPG"), (self.flip, "Lật ảnh và video")):
            self.tabs.addTab(tab, name)
        self.tabs.setDocumentMode(True)
        self.setCentralWidget(self.tabs)

        corner = QWidget()
        row = QHBoxLayout(corner)
        row.setContentsMargins(0, 4, 18, 4)
        self.device = QLabel(objectName="hint")
        self.update_btn = QPushButton("Kiểm tra phiên bản mới")
        self.update_btn.setMinimumWidth(210)
        self.update_btn.clicked.connect(lambda: self.check_update(True))
        row.addWidget(self.device)
        row.addWidget(QLabel(f"Phiên bản {updater.VERSION}", objectName="hint"))
        row.addWidget(self.update_btn)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)
        self.crop.device_changed.connect(lambda name: self.device.setText(f"Crop chạy bằng {name}  · "))

        self.sig = Signals()
        self.sig.update.connect(self.on_update)
        self.sig.progress.connect(self.on_progress)
        self.sig.ready.connect(self.on_ready)
        threading.Thread(target=updater.clean, args=(just_updated,), daemon=True).start()
        try:
            self.tabs.setCurrentIndex(int(settings().value("tab", 0)))
        except ValueError:
            pass
        self.check_update(False)

    def closeEvent(self, e):
        tabs = (self.crop, self.jpg, self.flip)
        if any(t.busy() for t in tabs):
            box = QMessageBox(QMessageBox.Question, NAME, "Tool đang xử lý dở. Bạn muốn dừng và thoát?", parent=self)
            leave = box.addButton("Dừng và thoát", QMessageBox.AcceptRole)
            box.setDefaultButton(box.addButton("Tiếp tục chạy", QMessageBox.RejectRole))
            box.exec()
            if box.clickedButton() is not leave:
                return e.ignore()
        settings().setValue("tab", self.tabs.currentIndex())
        for t in tabs:
            t.shutdown()
        e.accept()

    # ---- phiên bản mới
    def check_update(self, asked):
        self.update_btn.setEnabled(False)
        self.update_btn.setText("Đang kiểm tra...")

        def work():
            try:
                self.sig.update.emit(updater.check(), None, asked)
            except Exception as e:
                self.sig.update.emit(None, e, asked)
        threading.Thread(target=work, daemon=True).start()

    def on_update(self, new, err, asked):
        self.update_btn.setText(f"Cập nhật lên {new.version}" if new else
                                "Đã cập nhật xong" if self.just_updated and not asked else "Kiểm tra phiên bản mới")
        if not new and not asked:
            self.update_btn.setEnabled(True)
            return  # tự kiểm tra lúc mở tool thì không làm phiền
        box = QMessageBox(self)
        box.setWindowTitle("Phiên bản mới")
        get = None
        if new:
            auto = updater.can_install(new)
            box.setText(f"Đã có phiên bản {new.version}. Bạn đang dùng {updater.VERSION}.")
            box.setInformativeText(new.notes[:1500] + ("\n\nTool sẽ tự tải về, cập nhật rồi mở lại." if auto else ""))
            get = box.addButton("Cập nhật ngay" if auto else "Mở trang tải", QMessageBox.AcceptRole)
            box.addButton("Để sau", QMessageBox.RejectRole)
        elif isinstance(err, updater.NoRelease):
            box.setText("Tool này chưa có bản phát hành nào trên GitHub.")
        elif err:
            box.setIcon(QMessageBox.Warning)
            box.setText("Chưa kiểm tra được phiên bản mới.")
            box.setInformativeText(f"Hãy xem lại kết nối mạng rồi thử lại.\n{err}")
        else:
            box.setText(f"Bạn đang dùng bản mới nhất ({updater.VERSION}).")
        box.exec()  # nút vẫn khoá trong lúc này, để không mở hai hộp thoại hay tải hai lần
        self.update_btn.setEnabled(True)
        if get and box.clickedButton() is get:
            if auto:
                self.install(new)
            else:
                QDesktopServices.openUrl(QUrl(updater.PAGE))

    def install(self, new):
        """Tải ở nền, trong lúc đó vẫn dùng tool bình thường."""
        self.update_btn.setEnabled(False)
        self.on_progress(0)

        def work():
            try:
                self.sig.ready.emit(updater.download(new, lambda p: self.sig.progress.emit(int(p * 100))), None)
            except Exception as e:
                self.sig.ready.emit(None, e)
        threading.Thread(target=work, daemon=True).start()

    def on_progress(self, percent):
        self.update_btn.setText(f"Đang tải bản mới {percent}%" if percent < 100 else "Đang giải nén...")

    def on_ready(self, exe, err):
        if not err:
            if any(t.busy() for t in (self.crop, self.jpg, self.flip)):
                self.update_btn.setText("Chờ chạy xong để cập nhật")
                QTimer.singleShot(1000, lambda: self.on_ready(exe, None))
                return
            try:
                updater.launch(exe, "--apply", app_dir(), str(os.getpid()))
                self.close()
                return
            except OSError as e:
                err = e
        self.update_btn.setEnabled(True)
        self.update_btn.setText("Thử cập nhật lại")
        update_failed(self, "Tool không có quyền ghi vào thư mục đang chứa nó. Hãy chuyển thư mục tool sang chỗ khác, "
                            "ví dụ Desktop, rồi thử lại." if isinstance(err, PermissionError) else str(err))


def update_failed(parent, why):
    box = QMessageBox(QMessageBox.Warning, "Cập nhật", "Chưa cập nhật được, tool vẫn dùng bản cũ.", parent=parent)
    box.setInformativeText(why)
    page = box.addButton("Mở trang tải", QMessageBox.ActionRole)
    box.addButton("Đóng", QMessageBox.RejectRole)
    box.exec()
    if box.clickedButton() is page:
        QDesktopServices.openUrl(QUrl(updater.PAGE))


class ApplyWindow(QWidget):
    """Cửa sổ nhỏ của exe mới trong lúc thay file. Xong thì mở lại tool."""

    def __init__(self, target, pid):
        super().__init__(None, Qt.Window | Qt.CustomizeWindowHint | Qt.WindowTitleHint)
        self.target, self.pid = target, pid
        self.setWindowTitle(NAME)
        col = QVBoxLayout(self)
        col.setContentsMargins(24, 20, 24, 24)
        col.setSpacing(14)
        col.addWidget(QLabel(f"Đang cập nhật lên phiên bản {updater.VERSION}...\nTool sẽ tự mở lại sau vài giây."))
        col.addWidget(QProgressBar(textVisible=False, minimum=0, maximum=0))
        self.sig = Signals()
        self.sig.applied.connect(self.done)
        threading.Thread(target=self.work, daemon=True).start()

    def work(self):
        try:
            updater.wait_exit(self.pid)
            updater.apply(self.target, app_dir())
            self.sig.applied.emit(None)
        except Exception as e:
            self.sig.applied.emit(e)

    def done(self, err):
        self.hide()
        if err:
            update_failed(None, f"Hãy tắt hết các cửa sổ khác của tool rồi thử lại.\n{err}")
        updater.launch(os.path.join(self.target, updater.EXE), *([] if err else ["--updated"]))
        QApplication.exit()

    def closeEvent(self, e):
        e.ignore()  # đang thay file, không cho tắt giữa chừng


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setWindowIcon(QIcon(resource("icon.ico")))
    app.setStyleSheet(STYLE.replace("UI/", resource("ui").replace("\\", "/") + "/"))
    args = sys.argv[1:]
    if len(args) == 3 and args[0] == "--apply":
        app.setQuitOnLastWindowClosed(False)
        w = ApplyWindow(args[1], int(args[2]))
        w.show()
        sys.exit(app.exec())
    w = Window(args == ["--updated"])
    w.show()
    if args and args[0] != "--updated":  # thả ảnh lên biểu tượng exe: đưa vào tab đang mở
        w.tabs.currentWidget().add_paths(args)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
