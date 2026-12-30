"""Tab 3: lật ảnh và video."""
import os
import queue
import threading

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap, QTransform
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QHBoxLayout, QLabel, QListView, QListWidget,
                               QListWidgetItem, QProgressBar, QPushButton, QStackedLayout, QVBoxLayout, QWidget)

import flip
from common import ElideLabel, dropped, ext, open_folder, reveal, sibling

THUMB = 170
COLORS = {"done": "#0f766e", "error": "#c0262d", "run": "#9a5b00"}


class Item:
    def __init__(self, path):
        self.path, self.video = path, ext(path) in flip.VIDEOS
        self.state, self.progress, self.saved, self.thumb, self.row = "wait", 0, None, None, None


class Signals(QObject):
    thumb = Signal(object, object)
    progress = Signal(object, object, float)
    result = Signal(object, object, str, str)  # lượt chạy, file, trạng thái, chữ
    ended = Signal(object)


class FlipTab(QWidget):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.items, self.job, self.out_dir, self.last_folder = [], None, None, None
        self.sig = Signals()
        self.sig.thumb.connect(self.on_thumb)
        self.sig.progress.connect(self.on_progress)
        self.sig.result.connect(self.on_result)
        self.sig.ended.connect(self.on_ended)
        self.thumbs = queue.Queue()
        self.build()
        self.refresh()
        for _ in range(3):
            threading.Thread(target=self.thumb_loop, daemon=True).start()

    def build(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(18, 16, 18, 16)
        main.setSpacing(12)
        row = QHBoxLayout()
        self.h_btn, self.v_btn = QPushButton("⇆  Lật ngang", checkable=True), QPushButton("⇅  Lật dọc", checkable=True)
        self.h_btn.setChecked(True)
        for b in (self.h_btn, self.v_btn):
            b.setProperty("mode", True)
            b.setMinimumWidth(150)
            b.clicked.connect(self.change)
            row.addWidget(b)
        self.threads = QComboBox()
        self.threads.addItems([str(n) for n in range(1, 9)])
        # ffmpeg vốn đã dùng nhiều nhân cho mỗi video, nên mặc định khoảng 1 luồng cho mỗi 4 nhân
        self.threads.setCurrentText(str(max(2, min(6, round((os.cpu_count() or 4) / 4)))))
        row.addSpacing(8)
        row.addWidget(QLabel("Số luồng"))
        row.addWidget(self.threads)
        row.addStretch(1)
        self.add_btn, self.del_btn, self.clear_btn = (QPushButton(t) for t in ("Thêm file", "Bỏ file đang chọn", "Xoá hết"))
        self.add_btn.clicked.connect(self.pick_files)
        self.del_btn.clicked.connect(self.remove_selected)
        self.clear_btn.clicked.connect(self.clear)
        for b in (self.add_btn, self.del_btn, self.clear_btn):
            row.addWidget(b)
        main.addLayout(row)

        self.stack = QStackedLayout()
        self.empty = QLabel("Kéo thả ảnh, video hoặc cả thư mục vào đây", objectName="drop", alignment=Qt.AlignCenter)
        self.list = QListWidget()
        self.list.setViewMode(QListView.IconMode)
        self.list.setResizeMode(QListView.Adjust)
        self.list.setMovement(QListView.Static)
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setIconSize(QSize(THUMB, THUMB))
        self.list.setGridSize(QSize(THUMB + 24, THUMB + 62))
        self.list.setWordWrap(True)
        self.list.setMinimumHeight(80)
        self.list.itemSelectionChanged.connect(self.refresh)
        self.list.itemDoubleClicked.connect(self.open_item)
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.list)
        main.addLayout(self.stack, 1)

        self.bar = QProgressBar(textVisible=False, maximum=1000)
        main.addWidget(self.bar)
        foot = QHBoxLayout()
        self.status = ElideLabel()
        self.dir_btn = QPushButton("Chọn nơi lưu")
        self.dir_btn.clicked.connect(self.pick_dir)
        self.open_btn = QPushButton("Mở thư mục đã lưu")
        self.open_btn.clicked.connect(lambda: open_folder(self.last_folder))
        self.go = QPushButton("Bắt đầu lật", objectName="go")
        self.go.clicked.connect(self.start_or_stop)
        foot.addWidget(self.status, 1)
        for b in (self.dir_btn, self.open_btn, self.go):
            foot.addWidget(b)
        main.addLayout(foot)

    # ---- thêm file
    def busy(self):
        return self.job is not None

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not self.busy():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths(dropped(e))
        e.acceptProposedAction()

    def pick_files(self):
        pat = " ".join("*" + x for x in sorted(flip.IMAGES | flip.VIDEOS))
        self.add_paths(QFileDialog.getOpenFileNames(self, "Chọn ảnh và video", "", f"Ảnh và video ({pat})")[0])

    def add_paths(self, paths):
        if self.busy():
            return
        ok, have, skipped = flip.IMAGES | flip.VIDEOS, {os.path.normcase(i.path) for i in self.items}, 0
        for p in map(os.path.abspath, paths):
            files = [p]
            if os.path.isdir(p):
                files = [os.path.join(p, n) for n in sorted(os.listdir(p)) if ext(n) in ok]
            for f in files:
                if ext(f) not in ok:
                    skipped += 1
                elif os.path.normcase(f) not in have:
                    have.add(os.path.normcase(f))
                    it = Item(f)
                    it.row = QListWidgetItem(QIcon(self.canvas(None, it)), "")
                    it.row.setToolTip(f)
                    it.row.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
                    self.items.append(it)
                    self.list.addItem(it.row)
                    self.set(it, "wait", "Chờ")
                    self.thumbs.put(it)
        self.refresh()
        if skipped:
            self.status.setText(f"Bỏ qua {skipped} file không phải ảnh hoặc video")

    def thumb_loop(self):
        while True:
            it = self.thumbs.get()
            if it not in self.items:
                continue
            try:
                im = flip.thumbnail(it.path, THUMB)
            except Exception:
                im = None
            self.sig.thumb.emit(it, im)

    def on_thumb(self, it, im):
        if it in self.items and im:
            q = QImage(im.tobytes(), im.width, im.height, im.width * 3, QImage.Format_RGB888)
            it.thumb = QPixmap.fromImage(q.copy())
            it.row.setIcon(QIcon(self.canvas(it.thumb, it)))

    def canvas(self, thumb, it):
        """Ô vuông đều nhau, ảnh bên trong đã lật theo lựa chọn hiện tại."""
        c = QPixmap(THUMB, THUMB)
        c.fill(QColor("#e9e7e1"))
        p = QPainter(c)
        if thumb:
            t = thumb.transformed(QTransform().scale(-1 if self.h_btn.isChecked() else 1, -1 if self.v_btn.isChecked() else 1))
            p.drawPixmap((THUMB - t.width()) // 2, (THUMB - t.height()) // 2, t)
        if it.video:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(20, 20, 20, 190))
            p.drawRoundedRect(6, THUMB - 28, 50, 22, 5, 5)
            p.setPen(QColor("white"))
            p.drawText(6, THUMB - 28, 50, 22, Qt.AlignCenter, "Video")
        p.end()
        return c

    def remove_selected(self):
        for it in [i for i in self.items if i.row.isSelected()]:
            self.items.remove(it)
            self.list.takeItem(self.list.row(it.row))
        self.refresh()

    def clear(self):
        self.items = []
        self.list.clear()
        self.bar.setValue(0)
        self.refresh()

    # ---- hiển thị
    def set(self, it, state, text):
        it.state = state
        name = self.fontMetrics().elidedText(os.path.basename(it.path), Qt.ElideMiddle, THUMB)
        it.row.setText(f"{name}\n{self.fontMetrics().elidedText(text, Qt.ElideRight, THUMB)}")
        it.row.setToolTip(f"{it.path}\n{text}")
        it.row.setForeground(QColor(COLORS.get(state, "#2b2a27")))

    def change(self):
        """Đổi kiểu lật thì các file đã xong có thể chạy lại theo kiểu mới."""
        for it in self.items:
            self.set(it, "wait", "Chờ")
            it.row.setIcon(QIcon(self.canvas(it.thumb, it)))
        self.refresh()

    def folder_of(self, it):
        return self.out_dir or sibling(os.path.dirname(it.path), " _da lat")

    def refresh(self):
        idle, picked = not self.busy(), self.h_btn.isChecked() or self.v_btn.isChecked()
        self.stack.setCurrentIndex(1 if self.items else 0)
        for w in (self.h_btn, self.v_btn, self.threads, self.add_btn, self.dir_btn):
            w.setEnabled(idle)
        self.clear_btn.setEnabled(idle and bool(self.items))
        self.del_btn.setEnabled(idle and bool(self.list.selectedItems()))
        self.open_btn.setVisible(bool(self.last_folder))
        self.go.setText("Bắt đầu lật" if idle else "Đang dừng..." if self.job.stopped else "Dừng")
        self.go.setEnabled(picked and any(i.state != "done" for i in self.items) if idle else not self.job.stopped)
        n = lambda s: sum(i.state == s for i in self.items)
        parts = [f"{t} {n(s)}" for s, t in (("run", "đang chạy"), ("done", "xong"), ("error", "lỗi")) if n(s)]
        if not picked:
            text = "Hãy chọn lật ngang hoặc lật dọc"
        elif parts:
            text = f"{len(self.items)} file, " + ", ".join(parts)
        else:
            text = "Lưu vào: " + (self.folder_of(self.items[0]) if self.items else self.out_dir
                                  or "“tên thư mục gốc _da lat”, cạnh thư mục gốc")
        self.status.setText(text)
        self.status.setToolTip(text)

    def open_item(self, row):
        it = next(i for i in self.items if i.row is row)
        reveal(it.saved if it.saved and os.path.exists(it.saved) else it.path)

    def pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn nơi lưu", self.out_dir or "")
        if d:
            self.out_dir = os.path.normpath(d)
            self.refresh()

    # ---- chạy
    def start_or_stop(self):
        if self.busy():
            self.job.stop()
            return self.refresh()
        todo = [(i, self.folder_of(i)) for i in self.items if i.state != "done"]
        self.job = flip.Flipper(self.h_btn.isChecked(), self.v_btn.isChecked())
        self.batch = [i for i, _ in todo]
        for it in self.batch:
            it.progress = 0
            self.set(it, "wait", "Chờ")
        self.bar.setValue(0)
        pending = queue.Queue()
        for x in todo:
            pending.put(x)
        threading.Thread(target=self.run_all, args=(self.job, pending, int(self.threads.currentText())), daemon=True).start()
        self.refresh()

    def run_all(self, job, pending, count):
        def work():
            while True:
                try:
                    it, folder = pending.get_nowait()
                except queue.Empty:
                    return
                if job.stopped:
                    return
                self.sig.progress.emit(job, it, 0.0)
                try:
                    saved = job.run(it.path, folder, lambda p, it=it: self.sig.progress.emit(job, it, p))
                    self.sig.result.emit(job, it, "done", saved)
                except flip.Stopped:
                    self.sig.result.emit(job, it, "wait", "Đã dừng")
                except Exception as e:
                    self.sig.result.emit(job, it, "error", str(e))
        workers = [threading.Thread(target=work, daemon=True) for _ in range(count)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        self.sig.ended.emit(job)

    def show_total(self):
        self.bar.setValue(round(1000 * sum(i.progress for i in self.batch) / max(1, len(self.batch))))

    def on_progress(self, job, it, p):
        if job is not self.job:
            return
        fresh = it.state != "run"
        it.progress = p
        self.set(it, "run", f"Đang lật {p:.0%}" if it.video else "Đang lật")
        self.show_total()
        if fresh:
            self.refresh()

    def on_result(self, job, it, state, text):
        if job is not self.job:
            return
        it.progress = 0 if state == "wait" else 1
        if state == "done":
            it.saved, self.last_folder = text, os.path.dirname(text)
            text = "✓ Đã lưu"
        self.set(it, state, text)
        self.show_total()
        self.refresh()

    def on_ended(self, job):
        if job is self.job:
            self.job = None
            self.refresh()

    def shutdown(self):
        if self.job:
            job, self.job = self.job, None
            job.stop()
