"""Tab 1: crop trang phục, tự nhận diện."""
import os
import queue
import threading

from PySide6.QtCore import QObject, QPointF, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFileDialog, QHBoxLayout, QLabel,
                               QListWidget, QListWidgetItem, QMessageBox,
                               QProgressBar, QPushButton, QVBoxLayout, QWidget)

import core
from common import ElideLabel, settings
from core import OUTFIT, OUTFIT_SHOES

def pixmap(im):
    im = im.convert("RGB")
    q = QImage(im.tobytes(), im.width, im.height, im.width * 3, QImage.Format_RGB888)
    return QPixmap.fromImage(q.copy())


class Item:
    def __init__(self, path):
        self.path, self.preview, self.size = path, None, None
        self.lines, self.auto, self.warn, self.error = {}, {}, {}, None


class Signals(QObject):
    detected = Signal(object, object, object, object)  # item, ảnh nhỏ, kích thước, Result | lỗi
    device = Signal(str)
    saved = Signal(object, object)  # item, lỗi | None
    export_done = Signal(str)


class Preview(QWidget):
    """Xem trước; kéo 2 đường xanh để chỉnh tay."""
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.item, self.mode, self.drag = None, OUTFIT, None
        self.setMouseTracking(True)
        self.setMinimumSize(200, 120)

    def show_item(self, item, mode):
        self.item, self.mode, self.drag = item, mode, None
        self.update()

    def ready(self):
        return self.item and self.item.preview and self.mode in self.item.lines

    def image_rect(self):
        s = self.item.preview.size().scaled(self.size() - QSize(16, 16), Qt.KeepAspectRatio)
        return QRectF((self.width() - s.width()) / 2, (self.height() - s.height()) / 2, s.width(), s.height())

    def line_y(self):
        r, h = self.image_rect(), self.item.size[1]
        return [r.top() + v / h * r.height() for v in self.item.lines[self.mode]]

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHints(QPainter.SmoothPixmapTransform | QPainter.Antialiasing)
        if not self.ready():
            text = "Kéo thả ảnh hoặc cả thư mục vào đây"
            if self.item:
                text = self.item.error or "Đang nhận diện..."
            else:
                p.setPen(QPen(QColor("#b4b0a6"), 2, Qt.DashLine))
                p.drawRoundedRect(QRectF(self.rect()).adjusted(8, 8, -8, -8), 12, 12)
            p.setPen(QColor("#6d6a63"))
            p.drawText(self.rect().adjusted(24, 24, -24, -24), Qt.AlignCenter | Qt.TextWordWrap, text)
            return
        r = self.image_rect()
        p.drawPixmap(r, self.item.preview, QRectF(self.item.preview.rect()))
        a, b = self.line_y()
        shade = QColor(25, 24, 22, 165)
        p.fillRect(QRectF(r.left(), r.top(), r.width(), a - r.top()), shade)
        p.fillRect(QRectF(r.left(), b, r.width(), r.bottom() - b), shade)
        for y in (a, b):
            p.setPen(QPen(QColor("#2fb893"), 2))
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#2fb893"))
            p.drawRoundedRect(QRectF(r.center().x() - 24, y - 5, 48, 10), 5, 5)

    def nearest(self, y):
        d = [abs(y - v) for v in self.line_y()]
        i = d.index(min(d))
        return i if d[i] <= 14 else None

    def mousePressEvent(self, e):
        if self.ready() and e.button() == Qt.LeftButton:
            self.drag = self.nearest(e.position().y())

    def mouseMoveEvent(self, e):
        if not self.ready():
            return self.setCursor(Qt.ArrowCursor)
        y = e.position().y()
        if self.drag is None:
            return self.setCursor(Qt.ArrowCursor if self.nearest(y) is None else Qt.SizeVerCursor)
        r, h = self.image_rect(), self.item.size[1]
        v = round((y - r.top()) / r.height() * h)
        lines, gap = self.item.lines[self.mode], max(1, h // 50)
        if self.drag == 0:
            lines[0] = max(0, min(v, lines[1] - gap))
        else:
            lines[1] = min(h, max(v, lines[0] + gap))
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, _):
        self.drag = None


class CropTab(QWidget):
    device_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.items, self.out_dir, self.exporting = [], None, False
        self.mode = OUTFIT if settings().value("crop/mode") == OUTFIT else OUTFIT_SHOES  # nhớ kiểu dùng lần trước
        self.last_folder = None
        self.jobs = queue.Queue()
        self.sig = Signals()
        self.sig.detected.connect(self.on_detected)
        self.sig.saved.connect(self.on_saved)
        self.sig.device.connect(self.device_changed)
        self.sig.export_done.connect(self.on_export_done)
        self.build()
        self.refresh()
        self.worker = None

    def showEvent(self, e):
        super().showEvent(e)
        self.start_worker()

    def start_worker(self):
        """Chỉ nạp model khi tab này được dùng, để hai tab kia mở nhanh."""
        if not self.worker:
            self.worker = threading.Thread(target=self.detect_loop, daemon=True)
            self.worker.start()

    def busy(self):
        return self.exporting

    def shutdown(self):
        pass

    def build(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(18, 16, 18, 16)
        main.setSpacing(12)

        modes, group = QHBoxLayout(), QButtonGroup(self)
        self.mode_btn = {}
        for m, text in ((OUTFIT, "1. Chỉ trang phục\nCắt đầu và chân"),
                        (OUTFIT_SHOES, "2. Trang phục + giày\nChỉ cắt đầu, giữ tới đáy ảnh")):
            b = QPushButton(text, checkable=True)
            b.setProperty("mode", True)
            b.clicked.connect(lambda _=False, m=m: self.set_mode(m))
            group.addButton(b)
            modes.addWidget(b, 1)
            self.mode_btn[m] = b
        self.mode_btn[self.mode].setChecked(True)
        main.addLayout(modes)

        body = QHBoxLayout()
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.setIconSize(QSize(54, 72))
        self.list.setFixedWidth(330)
        self.list.setMinimumHeight(80)
        self.list.currentRowChanged.connect(lambda _: self.refresh())
        left.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.add_btn, self.del_btn, self.clear_btn = (QPushButton(t) for t in ("Thêm ảnh", "Bỏ ảnh này", "Xoá hết"))
        self.add_btn.clicked.connect(self.pick_files)
        self.del_btn.clicked.connect(self.remove_current)
        self.clear_btn.clicked.connect(self.clear)
        for b in (self.add_btn, self.del_btn, self.clear_btn):
            row.addWidget(b)
        left.addLayout(row)
        body.addLayout(left)
        right = QVBoxLayout()
        self.preview = Preview()
        self.preview.changed.connect(self.refresh_info)
        right.addWidget(self.preview, 1)
        info = QHBoxLayout()
        self.info = ElideLabel(objectName="hint")
        self.reset_btn = QPushButton("Về vị trí tự động")
        self.reset_btn.clicked.connect(self.reset_lines)
        info.addWidget(self.info, 1)
        info.addWidget(self.reset_btn)
        right.addLayout(info)
        body.addLayout(right, 1)
        main.addLayout(body, 1)

        self.bar = QProgressBar(textVisible=False)
        main.addWidget(self.bar)
        foot = QHBoxLayout()
        self.status = ElideLabel()
        self.dir_btn = QPushButton("Chọn nơi lưu")
        self.dir_btn.clicked.connect(self.pick_dir)
        self.open_btn = QPushButton("Mở thư mục đã lưu")
        self.open_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.last_folder)))
        self.go = QPushButton("Crop tất cả", objectName="go")
        self.go.clicked.connect(self.export)
        foot.addWidget(self.status, 1)
        for b in (self.dir_btn, self.open_btn, self.go):
            foot.addWidget(b)
        main.addLayout(foot)

    # ---- thêm ảnh
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not self.exporting:
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])
        e.acceptProposedAction()

    def pick_files(self):
        pat = " ".join("*" + x for x in sorted(core.EXTS))
        self.add_paths(QFileDialog.getOpenFileNames(self, "Chọn ảnh", "", f"Ảnh ({pat})")[0])

    def add_paths(self, paths):
        if self.exporting:
            return
        self.start_worker()
        have, skipped = {os.path.normcase(i.path) for i in self.items}, 0
        for p in paths:
            if os.path.isdir(p):
                files = [os.path.join(p, n) for n in sorted(os.listdir(p))]
                files = [f for f in files if os.path.splitext(f)[1].lower() in core.EXTS]
            else:
                files = [p]
            for f in files:
                f = os.path.abspath(f)
                if os.path.splitext(f)[1].lower() not in core.EXTS:
                    skipped += 1
                    continue
                if os.path.normcase(f) in have:
                    continue
                have.add(os.path.normcase(f))
                it = Item(f)
                self.items.append(it)
                self.list.addItem(QListWidgetItem(os.path.basename(f) + "\nĐang nhận diện..."))
                self.jobs.put(it)
        if self.list.currentRow() < 0 and self.items:
            self.list.setCurrentRow(0)
        self.refresh()
        if skipped:
            self.status.setText(f"Bỏ qua {skipped} file không phải ảnh hỗ trợ")

    def detect_loop(self):
        det, shown = None, None
        try:
            det = core.Detector()  # nạp sẵn để ảnh đầu tiên không phải chờ
        except Exception:
            pass  # thử lại khi có ảnh, lỗi sẽ hiện ở từng ảnh
        while True:
            if det and det.device != shown:
                shown = det.device
                self.sig.device.emit(shown)
            it = self.jobs.get()
            if it not in self.items:
                continue
            try:
                det = det or core.Detector()
                im = core.to_rgb(core.load_image(it.path))
                res = det.detect(im)
                size = im.size
                im.thumbnail((1400, 1400))
                self.sig.detected.emit(it, im, size, res)
            except Exception as e:
                self.sig.detected.emit(it, None, None, f"Không đọc được ảnh: {e}")

    def on_detected(self, it, im, size, res):
        if it not in self.items:
            return
        row = self.items.index(it)
        if im is None:
            it.error = res
        else:
            it.preview, it.size, it.warn = pixmap(im), size, res.warnings
            it.auto = {m: (res.top, b) for m, b in res.bottoms.items()}
            it.lines = {m: list(v) for m, v in it.auto.items()}
            self.list.item(row).setIcon(QIcon(it.preview.scaled(108, 144, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        self.label(it)
        self.refresh()

    # ---- hiển thị
    def current(self):
        r = self.list.currentRow()
        return self.items[r] if 0 <= r < len(self.items) else None

    def label(self, it, text=None):
        if text is None:
            text = "Lỗi, không đọc được" if it.error else "Đang nhận diện..."
            if it.lines:
                w = it.warn.get(self.mode)
                text = "⚠ " + w if w else "Sẵn sàng"
        self.list.item(self.items.index(it)).setText(os.path.basename(it.path) + "\n" + text)

    def set_mode(self, m):
        self.mode = m
        settings().setValue("crop/mode", m)
        for it in self.items:
            self.label(it)
        self.refresh()

    def refresh_info(self):
        it = self.current()
        ok = bool(it and it.lines)
        self.reset_btn.setEnabled(ok and tuple(it.lines[self.mode]) != it.auto[self.mode])
        if ok:
            a, b = it.lines[self.mode]
            self.info.setText(f"Kết quả {it.size[0]} × {b - a} px. Kéo đường xanh để chỉnh tay.")
        else:
            self.info.setText("")

    def refresh(self):
        self.preview.show_item(self.current(), self.mode)
        self.refresh_info()
        done = sum(bool(i.lines or i.error) for i in self.items)
        ready = sum(bool(i.lines) for i in self.items)
        busy = done < len(self.items)
        for b in (self.add_btn, self.dir_btn, *self.mode_btn.values()):
            b.setEnabled(not self.exporting)
        for b in (self.del_btn, self.clear_btn):
            b.setEnabled(bool(self.items) and not self.exporting)
        self.preview.setEnabled(not self.exporting)
        self.open_btn.setVisible(bool(self.last_folder))
        self.go.setEnabled(ready > 0 and not busy and not self.exporting)
        self.go.setText(f"Crop {ready} ảnh" if ready else "Crop tất cả")
        if not self.exporting:
            self.bar.setMaximum(max(1, len(self.items)))
            self.bar.setValue(done if busy else 0)
            if busy:
                self.status.setText(f"Đang nhận diện {done}/{len(self.items)}")
            else:
                it = self.current()
                where = self.out_dir or (core.default_folder(it.path) if it else "“tên thư mục gốc _crop”, cạnh thư mục gốc")
                self.status.setText(f"Lưu vào: {where}")
                self.status.setToolTip(where)

    def reset_lines(self):
        it = self.current()
        it.lines[self.mode] = list(it.auto[self.mode])
        self.refresh()

    def remove_current(self):
        r = self.list.currentRow()
        if r >= 0:
            del self.items[r]
            self.list.takeItem(r)
            self.refresh()

    def clear(self):
        self.items = []
        self.list.clear()
        self.refresh()

    # ---- lưu
    def pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn nơi lưu", self.out_dir or "")
        if d:
            self.out_dir = os.path.normpath(d)
            self.refresh()

    def export(self):
        jobs = [(i, *i.lines[self.mode]) for i in self.items if i.lines]
        self.exporting, self.errors, self.count = True, [], 0
        self.refresh()
        self.bar.setMaximum(len(jobs))
        self.bar.setValue(0)
        threading.Thread(target=self.export_loop, args=(jobs, self.mode, self.out_dir), daemon=True).start()

    def export_loop(self, jobs, mode, out_dir):
        folder = ""
        for it, a, b in jobs:
            target = out_dir or core.default_folder(it.path)
            try:
                core.save_crop(it.path, a, b, mode, target)
                folder = folder or target
                self.sig.saved.emit(it, None)
            except Exception as e:
                self.sig.saved.emit(it, str(e))
        self.sig.export_done.emit(folder)

    def on_saved(self, it, err):
        self.count += 1
        self.bar.setValue(self.count)
        self.status.setText(f"Đang lưu {self.count}/{self.bar.maximum()}")
        self.label(it, "Lỗi khi lưu" if err else "✓ Đã lưu")
        if err:
            self.errors.append(f"{os.path.basename(it.path)}: {err}")

    def on_export_done(self, folder):
        self.exporting = False
        self.last_folder = folder or self.last_folder
        self.refresh()
        self.status.setText(f"Đã lưu {self.count - len(self.errors)} ảnh" + (f" vào {folder}" if folder else ""))
        if self.errors:
            QMessageBox.warning(self, "Có ảnh không lưu được", "\n".join(self.errors[:15]))
