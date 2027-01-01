"""Kiểm tra, tải và cài phiên bản mới từ GitHub.

Cách thay bản: bản mới được giải nén vào _update cạnh file exe, rồi chính exe mới chạy từ đó với
--apply, đợi bản cũ tắt, đổi tên file cũ thành .old, chép file mới vào và mở lại tool.
Có lỗi ở bước nào thì trả lại nguyên bản cũ.
"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from typing import NamedTuple

import common

VERSION = "1.2.0"
REPO = "cauchunho143/bo-cong-cu-anh"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"
ASSET, EXE = "BoCongCuAnh.zip", "BoCongCuAnh.exe"
PARTS = ("_internal", EXE)  # chỉ thay đúng hai thứ này; cài đặt và file khác giữ nguyên


class NoRelease(Exception):
    """Trên GitHub chưa có bản phát hành nào."""


class Release(NamedTuple):
    version: str
    notes: str
    url: str
    sha256: str
    size: int


def parse(tag):
    nums = [int(n) for n in re.findall(r"\d+", tag.split("-")[0])[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def fetch(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": "BoCongCuAnh"})
    return urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context())


def check(url=None):
    """Trả về Release mới hơn, hoặc None nếu đang dùng bản mới nhất."""
    try:
        with fetch(url or API, 10) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NoRelease from None
        raise
    tag = data["tag_name"]
    if parse(tag) <= parse(VERSION):
        return None
    a = next((a for a in data.get("assets", []) if a["name"] == ASSET), {})
    digest = a.get("digest") or ""
    return Release(tag.lstrip("vV"), (data.get("body") or "").strip(), a.get("browser_download_url", ""),
                   digest[7:].lower() if digest.startswith("sha256:") else "", a.get("size", 0))


def can_install(new):
    return bool(getattr(sys, "frozen", False) and new.url and new.sha256)


def staging():
    return os.path.join(common.app_dir(), "_update")


def download(new, progress):
    """Tải, kiểm tra mã SHA-256 và giải nén. Trả về đường dẫn exe mới."""
    folder = os.path.join(staging(), str(os.getpid()))  # hai cửa sổ cùng cập nhật thì không đụng nhau
    remove(folder)
    os.makedirs(folder)
    try:
        path, sha, got = os.path.join(folder, ASSET), hashlib.sha256(), 0
        with fetch(new.url, 30) as r, open(path, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                sha.update(chunk)
                got += len(chunk)
                progress(min(1.0, got / new.size) if new.size else 0)
        if sha.hexdigest() != new.sha256:
            raise OSError("File tải về không khớp mã kiểm tra, hãy thử lại.")
        with zipfile.ZipFile(path) as z:
            z.extractall(folder)
        os.remove(path)
        root = os.path.join(folder, "BoCongCuAnh")
        if not all(os.path.exists(os.path.join(root, p)) for p in PARTS):
            raise OSError("Bản tải về bị thiếu file.")
        return os.path.join(root, EXE)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def launch(exe, *args):
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")  # exe mới phải dùng thư viện của chính nó
    subprocess.Popen([exe, *args], env=env, cwd=os.path.expanduser("~"), close_fds=True)


def wait_exit(pid, seconds=60):
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if h:
        k.WaitForSingleObject(ctypes.c_void_p(h), seconds * 1000)
        k.CloseHandle(ctypes.c_void_p(h))


def remove(path):
    if os.path.isdir(path):
        shutil.rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def retry(work, *args, seconds):
    """File có thể còn bị giữ vài giây sau khi tool cũ tắt (hoặc do phần mềm diệt virus đang quét)."""
    end = time.monotonic() + seconds
    while True:
        try:
            return work(*args)
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.3)


def apply(target, source, patience=10):
    """Thay file ở thư mục target bằng file ở source. Lỗi thì trả lại bản cũ."""
    moved = []
    try:
        for name in PARTS:
            dst = os.path.join(target, name)
            retry(remove, dst + ".old", seconds=patience)
            retry(os.rename, dst, dst + ".old", seconds=patience)
            moved.append(dst)
        for name in PARTS:
            src, dst = os.path.join(source, name), os.path.join(target, name)
            (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, dst)
    except BaseException:
        for dst in reversed(moved):
            retry(remove, dst, seconds=patience)
            retry(os.rename, dst + ".old", dst, seconds=patience)
        raise


def clean(just_updated):
    """Dọn file của lần cập nhật trước. Không đụng vào lần tải có thể đang chạy ở cửa sổ khác."""
    if not getattr(sys, "frozen", False):
        return
    for path in [staging()] + [os.path.join(common.app_dir(), p + ".old") for p in PARTS]:
        try:
            if os.path.exists(path) and (just_updated or time.time() - os.path.getmtime(path) > 3600):
                retry(remove, path, seconds=20 if just_updated else 0)
        except OSError:
            pass
