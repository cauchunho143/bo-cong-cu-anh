"""Phần dùng chung của các tab."""
import os
import subprocess
import sys

from PySide6.QtCore import QSettings, QUrl
from PySide6.QtGui import QDesktopServices

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def resource(*parts):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def app_dir():
    return os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))


def settings():
    """Cài đặt nằm cạnh file exe, chép tool đi đâu thì theo tới đó."""
    return QSettings(os.path.join(app_dir(), "caidat.ini"), QSettings.IniFormat)


def sibling(folder, suffix):
    """F:\\Ảnh\\Bộ 1 + " _JPG" -> F:\\Ảnh\\Bộ 1 _JPG; ngay gốc ổ đĩa thì F:\\_JPG"""
    folder = os.path.abspath(folder)
    if os.path.dirname(folder) == folder:
        return os.path.join(folder, suffix.strip())
    return folder + suffix


def ext(path):
    return os.path.splitext(path)[1].lower()


def size_text(n):
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20)):
        if n >= step:
            return f"{n / step:.1f} {unit}"
    return f"{max(1 if n else 0, n >> 10)} KB"


def open_folder(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def reveal(path):
    if os.path.exists(path):
        subprocess.Popen(f'explorer.exe /select,"{os.path.normpath(path)}"')


def dropped(event):
    return [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
