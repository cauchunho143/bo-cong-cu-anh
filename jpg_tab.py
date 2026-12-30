"""Tab 2: đổi ảnh sang JPG. Phần chuyển đổi là bộ máy gốc của ImgToJpg (JpgEngine.exe)."""
import os
import stat
import subprocess
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton,
                               QSlider, QStackedLayout, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from common import NO_WINDOW, ElideLabel, dropped, ext, open_folder, resource, reveal, settings, sibling, size_text

EXTS = set(""".png .webp .heic .heif .hif .avif .bmp .dib .gif .tif .tiff .ico .jpg .jpeg .jpe .jfif
.wdp .jxr .hdp .dds .dng .cr2 .cr3 .nef .arw .orf .rw2 .raf""".split())
AUTO, BESIDE, CUSTOM = range(3)
COLORS = {"Done": "#0f766e", "Failed": "#c0262d", "Running": "#9a5b00"}


class Job:
    def __init__(self, source, root, subdir):
        self.source, self.root, self.subdir = source, root, subdir
        try:
            self.size = os.path.getsize(source)
        except OSError:
            self.size = 0
        self.state, self.out_size, self.target, self.row = "Waiting", 0, "", None


def scan(paths):
    """Tìm ảnh trong các file/thư mục được thả, kể cả thư mục con."""
    found, ignored = [], 0

    def walk(folder, rel, root):
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            return
        subs = []
        for e in entries:
            try:
                if e.is_dir():
                    if not e.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        subs.append(e)
                elif ext(e.name) in EXTS:
                    found.append(Job(e.path, root, rel))
            except OSError:
                pass
        for e in subs:
            walk(e.path, os.path.join(rel, e.name), root)

    for p in map(os.path.abspath, paths):
        if os.path.isdir(p):
            walk(p, os.path.basename(p) or p[0], p)
        elif ext(p) in EXTS and os.path.isfile(p):
            found.append(Job(p, os.path.dirname(p), ""))
        else:
            ignored += 1
    return found, ignored


class Signals(QObject):
    scanned = Signal(object, int)
    changed = Signal(object, int, str, object, str, str)  # lượt chạy, thứ tự, trạng thái, cỡ, file, ghi chú
    ended = Signal(object, bool)


class JpgTab(QWidget):
    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.jobs, self.batch, self.proc, self.scanning, self.stopping = [], [], None, 0, False
        self.finished = 0
        self.sig = Signals()
        self.sig.scanned.connect(self.on_scanned)
        self.sig.changed.connect(self.on_changed)
        self.sig.ended.connect(self.on_ended)
        self.build()
        self.load()
        self.refresh()

    def build(self):
        main = QVBoxLayout(self)
        main.setContentsMargins(18, 16, 18, 16)
        main.setSpacing(12)

        row = QHBoxLayout()
        self.count = ElideLabel()
        self.add_btn, self.dir_add_btn, self.del_btn, self.clear_btn = (
            QPushButton(t) for t in ("Thêm ảnh", "Thêm thư mục", "Bỏ ảnh đang chọn", "Xoá hết"))
        self.add_btn.clicked.connect(self.pick_files)
        self.dir_add_btn.clicked.connect(self.pick_folder)
        self.del_btn.clicked.connect(self.remove_selected)
        self.clear_btn.clicked.connect(self.clear)
        row.addWidget(self.count, 1)
        for b in (self.add_btn, self.dir_add_btn, self.del_btn, self.clear_btn):
            row.addWidget(b)
        main.addLayout(row)

        self.stack = QStackedLayout()
        self.empty = QLabel("Kéo thả ảnh hoặc cả thư mục vào đây\n\nPNG, WEBP, HEIC, AVIF, BMP, GIF, TIFF, ICO, ảnh RAW...",
                            objectName="drop", alignment=Qt.AlignCenter)
        self.list = QTreeWidget(rootIsDecorated=False, uniformRowHeights=True)
        self.list.setMinimumHeight(80)
        self.list.setHeaderLabels(["Tên ảnh", "Dung lượng", "Trạng thái"])
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.list.setColumnWidth(1, 110)
        self.list.setColumnWidth(2, 260)
        self.list.itemSelectionChanged.connect(self.refresh)
        self.list.itemDoubleClicked.connect(self.open_item)
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.list)
        main.addLayout(self.stack, 1)

        self.options = QWidget()
        grid = QVBoxLayout(self.options)
        grid.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(["Thư mục gốc + “ _JPG” (mặc định)", "Cạnh ảnh gốc", "Thư mục tự chọn"])
        self.mode.setMinimumWidth(270)
        self.mode.currentIndexChanged.connect(self.show_mode)
        self.custom = QLineEdit(readOnly=True, placeholderText="Chưa chọn thư mục")
        self.custom.setAcceptDrops(False)
        self.browse = QPushButton("Chọn...")
        self.browse.clicked.connect(self.pick_out)
        self.where = ElideLabel(objectName="hint")
        row.addWidget(QLabel("Lưu vào"))
        row.addWidget(self.mode)
        row.addWidget(self.where, 1)
        row.addWidget(self.custom, 1)
        row.addWidget(self.browse)
        grid.addLayout(row)
        row = QHBoxLayout()
        self.quality = QSlider(Qt.Horizontal, minimum=10, maximum=100, value=92)
        self.quality.setFixedWidth(220)
        self.quality.setToolTip("Ảnh vốn đã là JPG được giữ nguyên, không nén lại")
        self.quality_text = QLabel("92")
        self.quality_text.setFixedWidth(32)
        self.quality.valueChanged.connect(lambda v: self.quality_text.setText(str(v)))
        self.threads = QComboBox()
        cpu = os.cpu_count() or 4
        self.threads.addItem(f"Tự động ({cpu})", 0)
        n = 1
        while n < cpu:
            self.threads.addItem(str(n), n)
            n *= 2
        self.auto = QCheckBox("Tự chuyển ngay khi thả ảnh")
        self.overwrite = QCheckBox("Ghi đè file trùng tên")
        for w in (QLabel("Chất lượng"), self.quality, self.quality_text, QLabel("Luồng"), self.threads):
            row.addWidget(w)
        row.addSpacing(12)
        row.addWidget(self.auto)
        row.addWidget(self.overwrite)
        row.addStretch(1)
        grid.addLayout(row)
        main.addWidget(self.options)

        self.bar = QProgressBar(textVisible=False)
        main.addWidget(self.bar)
        foot = QHBoxLayout()
        self.status = ElideLabel("Sẵn sàng")
        self.open_btn = QPushButton("Mở thư mục đã lưu")
        self.open_btn.clicked.connect(self.open_result)
        self.go = QPushButton("Chuyển sang JPG", objectName="go")
        self.go.clicked.connect(self.start_or_stop)
        foot.addWidget(self.status, 1)
        foot.addWidget(self.open_btn)
        foot.addWidget(self.go)
        main.addLayout(foot)

    # ---- cài đặt
    def load(self):
        s = settings()
        num = lambda k, d: int(s.value("jpg/" + k, d))
        try:
            self.custom.setText(s.value("jpg/out", ""))
            self.mode.setCurrentIndex(num("mode", 0))
            self.quality.setValue(num("quality", 92))
            self.threads.setCurrentIndex(max(0, self.threads.findData(num("threads", 0))))
            self.auto.setChecked(num("auto", 0) == 1)
            self.overwrite.setChecked(num("overwrite", 0) == 1)
        except ValueError:
            pass  # file cài đặt bị sửa hỏng: dùng mặc định

    def save(self):
        s = settings()
        for k, v in (("out", self.custom.text()), ("mode", self.mode.currentIndex()), ("quality", self.quality.value()),
                     ("threads", self.threads.currentData()), ("auto", int(self.auto.isChecked())),
                     ("overwrite", int(self.overwrite.isChecked()))):
            s.setValue("jpg/" + k, v)

    # ---- thêm ảnh
    def busy(self):
        return self.proc is not None

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not self.busy():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths(dropped(e))
        e.acceptProposedAction()

    def pick_files(self):
        pat = " ".join("*" + x for x in sorted(EXTS))
        self.add_paths(QFileDialog.getOpenFileNames(self, "Chọn ảnh", "", f"Ảnh ({pat})")[0])

    def pick_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục ảnh")
        if d:
            self.add_paths([d])

    def add_paths(self, paths):
        if not paths or self.busy():
            return
        self.scanning += 1
        self.status.setText("Đang quét ảnh...")
        self.refresh()
        threading.Thread(target=lambda: self.sig.scanned.emit(*scan(paths)), daemon=True).start()

    def on_scanned(self, found, ignored):
        self.scanning -= 1
        known, fresh = {os.path.normcase(j.source) for j in self.jobs}, []
        for j in found:
            key = os.path.normcase(j.source)
            if key in known:
                continue
            known.add(key)
            j.row = QTreeWidgetItem([os.path.basename(j.source), size_text(j.size), "Chờ"])
            j.row.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            j.row.setToolTip(0, j.source)
            fresh.append(j)
        self.jobs += fresh
        self.list.addTopLevelItems([j.row for j in fresh])
        self.status.setText(f"Đã thêm {len(fresh)} ảnh" + (f", bỏ qua {ignored} file không phải ảnh" if ignored else ""))
        self.refresh()
        if self.auto.isChecked() and fresh and not self.scanning and not self.busy():
            self.start()

    def remove_selected(self):
        rows = {id(r) for r in self.list.selectedItems()}
        keep = [j for j in self.jobs if id(j.row) not in rows]
        for j in self.jobs:
            if id(j.row) in rows:
                self.list.takeTopLevelItem(self.list.indexOfTopLevelItem(j.row))
        self.jobs = keep
        self.refresh()

    def clear(self):
        self.jobs, self.batch = [], []
        self.list.clear()
        self.bar.setValue(0)
        self.status.setText("Sẵn sàng")
        self.refresh()

    # ---- hiển thị
    def show_mode(self):
        mode = self.mode.currentIndex()
        for w in (self.custom, self.browse):
            w.setVisible(mode == CUSTOM)
        self.where.setVisible(mode != CUSTOM)
        if mode == BESIDE:
            self.where.setText("JPG nằm cùng thư mục với từng ảnh gốc")
            return
        dirs = list(dict.fromkeys(sibling(j.root, " _JPG") for j in self.jobs))
        more = f"  (+{len(dirs) - 1} thư mục)" if len(dirs) > 1 else ""
        self.where.setText(dirs[0] + more if dirs else "Ví dụ: D:\\Ảnh → D:\\Ảnh _JPG")
        self.where.setToolTip("\n".join(dirs[:20]))

    def refresh(self):
        idle = not self.busy()
        self.stack.setCurrentIndex(1 if self.jobs else 0)
        self.count.setText(f"{len(self.jobs)} ảnh, {size_text(sum(j.size for j in self.jobs))}" if self.jobs else "")
        for w in (self.options, self.add_btn, self.dir_add_btn):
            w.setEnabled(idle)
        self.clear_btn.setEnabled(idle and bool(self.jobs))
        self.del_btn.setEnabled(idle and bool(self.list.selectedItems()))
        self.go.setText("Chuyển sang JPG" if idle else "Đang dừng..." if self.stopping else "Dừng")
        self.go.setEnabled(not self.stopping if not idle else bool(self.jobs) and not self.scanning)
        self.open_btn.setVisible(idle and any(j.state == "Done" for j in self.batch))
        self.show_mode()

    def open_item(self, row):
        j = next(j for j in self.jobs if j.row is row)
        reveal(j.target if j.state == "Done" and os.path.exists(j.target) else j.source)

    def open_result(self):
        j = next(j for j in self.batch if j.state == "Done")
        folder = os.path.dirname(j.target)
        for top in (sibling(j.root, " _JPG"), self.custom.text()):  # mở thư mục trên cùng, không phải thư mục con
            if top and os.path.normcase(folder + "\\").startswith(os.path.normcase(os.path.normpath(top)).rstrip("\\") + "\\"):
                folder = top
        open_folder(folder)

    def pick_out(self):
        d = QFileDialog.getExistingDirectory(self, "Chọn thư mục lưu ảnh JPG", self.custom.text())
        if d:
            self.custom.setText(os.path.normpath(d))

    # ---- chạy
    def start_or_stop(self):
        if not self.busy():
            return self.start()
        self.stopping = True
        self.send_cancel()
        self.refresh()

    def send_cancel(self):
        try:
            self.proc.stdin.close()  # hết dữ liệu vào = dừng sau ảnh đang làm dở
        except OSError:
            pass

    def start(self):
        mode, out = self.mode.currentIndex(), self.custom.text()
        if mode == CUSTOM:
            try:
                if not out:
                    raise OSError("Bạn chưa chọn thư mục lưu.")
                os.makedirs(out, exist_ok=True)
            except OSError as e:
                QMessageBox.warning(self, "Đổi sang JPG", f"Không dùng được thư mục lưu:\n{e}")
                return
        # Chỉ làm ảnh chưa xong; nếu xong hết rồi thì làm lại cả danh sách
        self.batch = [j for j in self.jobs if j.state not in ("Done", "Skipped")] or list(self.jobs)
        lines = [f"{mode}\t{self.quality.value()}\t{int(self.overwrite.isChecked())}\t{self.threads.currentData()}",
                 out if mode == CUSTOM else ""]
        lines += [f"{j.source}\t{j.root}\t{j.subdir}" for j in self.batch] + ["go", ""]
        try:
            self.proc = subprocess.Popen([resource("bin", "JpgEngine.exe")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except OSError as e:
            QMessageBox.warning(self, "Đổi sang JPG", f"Không chạy được bộ chuyển đổi:\n{e}")
            return
        for j in self.batch:
            j.state, j.out_size, j.target = "Waiting", 0, ""
            self.paint_row(j, "Chờ")
        self.finished, self.stopping, self.began = 0, False, time.monotonic()
        self.bar.setMaximum(len(self.batch))
        self.bar.setValue(0)
        self.status.setText(f"Đang chuyển 0/{len(self.batch)}")
        threading.Thread(target=self.talk, args=(self.proc, "\n".join(lines).encode()), daemon=True).start()
        self.refresh()

    def talk(self, proc, data):
        clean = False
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except (OSError, ValueError):
            pass
        for raw in proc.stdout:
            f = raw.decode("utf-8", "replace").rstrip("\r\n").split("\t")
            if f[0] == "end":
                clean = True
            elif f[0] == "job" and len(f) == 6:
                self.sig.changed.emit(proc, int(f[1]), f[2], int(f[3]), f[4], f[5])
        proc.wait()
        self.sig.ended.emit(proc, clean)

    def paint_row(self, j, text):
        j.row.setText(2, text)
        j.row.setToolTip(2, text)
        j.row.setForeground(2, QColor(COLORS.get(j.state, "#6d6a63")))

    def on_changed(self, proc, i, state, size, target, text):
        if proc is not self.proc:
            return
        j = self.batch[i]
        j.state, j.out_size, j.target = state, size, target
        self.paint_row(j, text)
        if state != "Running":
            self.finished += 1
            self.bar.setValue(self.finished)
            self.status.setText(f"Đang chuyển {self.finished}/{len(self.batch)}")

    def on_ended(self, proc, clean):
        if proc is not self.proc:
            return
        for j in self.batch:
            if j.state == "Running":
                j.state = "Failed"
                self.paint_row(j, "Bị gián đoạn")
        stopped, self.proc, self.stopping = self.finished < len(self.batch), None, False
        by = lambda s: [j for j in self.batch if j.state == s]
        done = by("Done")
        text = f"{'Đã dừng' if stopped else 'Xong'}: {len(done)} ảnh trong {time.monotonic() - self.began:.1f} giây"
        if done:
            text += f", {size_text(sum(j.size for j in done))} → {size_text(sum(j.out_size for j in done))}"
        if by("Skipped"):
            text += f", {len(by('Skipped'))} đã là JPG"
        if by("Failed"):
            text += f", {len(by('Failed'))} lỗi"
            self.list.scrollToItem(by("Failed")[0].row)
        if not clean:
            text = "Bộ chuyển đổi bị tắt giữa chừng. " + text
        self.status.setText(text)
        self.refresh()

    def shutdown(self):
        self.save()
        if self.proc:
            self.send_cancel()
            try:
                self.proc.wait(5)  # để ảnh đang ghi dở được ghi xong hoặc dọn sạch
            except subprocess.TimeoutExpired:
                self.proc.kill()
