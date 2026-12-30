"""Lật ảnh và video (không phụ thuộc giao diện)."""
import os
import re
import subprocess
import threading
import uuid

from PIL import Image, ImageOps

from common import NO_WINDOW, ext, resource

IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif", ".heic", ".heif", ".tif", ".tiff"}
VIDEOS = {".mov", ".mp4", ".m4v", ".mkv", ".avi", ".webm", ".3gp", ".wmv", ".flv", ".mts", ".m2ts"}


class Stopped(Exception):
    pass


def ffmpeg(*args):
    return [resource("bin", "ffmpeg.exe"), "-hide_banner", "-nostdin", *args]


def open_image(path):
    try:
        im = Image.open(path)
        im.load()
        return ImageOps.exif_transpose(im)
    except Exception:
        if ext(path) in (".heic", ".heif"):
            raise ValueError("Ảnh HEIC cần đổi sang JPG trước (tab Đổi sang JPG)") from None
        raise ValueError("Không đọc được ảnh này") from None


def on_white(im):
    """JPG không có nền trong suốt."""
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        return Image.alpha_composite(Image.new("RGBA", im.size, "white"), im).convert("RGB")
    return im if im.mode in ("RGB", "L") else im.convert("RGB")


def thumbnail(path, size):
    """Ảnh xem trước (PIL RGB) của ảnh hoặc video."""
    if ext(path) not in VIDEOS:
        im = on_white(open_image(path))
        im.thumbnail((size, size))
        return im.convert("RGB")
    p = subprocess.run(ffmpeg("-v", "error", "-i", path, "-frames:v", "1", "-vf",
                              f"scale={size}:{size}:force_original_aspect_ratio=decrease", "-f", "image2pipe", "-c:v", "png", "-"),
                       capture_output=True, creationflags=NO_WINDOW, timeout=60)
    from io import BytesIO
    return Image.open(BytesIO(p.stdout)).convert("RGB")


def save_new(tmp, folder, stem, suffix):
    """Đổi tên file tạm thành <gốc>_lat.<đuôi>, tự thêm số nếu đã có. Không bao giờ ghi đè."""
    i = 1
    while True:
        target = os.path.join(folder, f"{stem}_lat{f' ({i})' if i > 1 else ''}{suffix}")
        try:
            os.rename(tmp, target)  # trên Windows, rename báo lỗi nếu tên đã tồn tại
            return target
        except FileExistsError:
            i += 1


def probe(path):
    """Đọc thông tin video từ phần đầu mà ffmpeg in ra."""
    p = subprocess.run(ffmpeg("-i", path), capture_output=True, creationflags=NO_WINDOW)
    text = p.stderr.decode("utf-8", "replace").split("At least one output file")[0]
    videos = [m for m in re.finditer(r"Stream #0:(\d+).*?: Video: (.*)", text) if "(attached pic)" not in m[2]]
    if not videos:
        raise ValueError("File không phải video hợp lệ")
    d = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    a = re.search(r"Stream #0:\d+.*?: Audio: (\w+)", text)
    return {"index": videos[0][1], "ten_bit": bool(re.search(r"p0?1[02]", videos[0][2])),
            "audio": a and a[1], "duration": int(d[1]) * 3600 + int(d[2]) * 60 + float(d[3]) if d else 0}


class Flipper:
    """Lật từng file; stop() dừng mọi video đang chạy."""

    def __init__(self, h, v):
        self.h, self.v, self.stopped = h, v, False
        self.procs, self.lock = set(), threading.Lock()

    def stop(self):
        with self.lock:
            self.stopped = True
            for p in self.procs:
                p.kill()

    def run(self, src, folder, progress=lambda p: None):
        if self.stopped:
            raise Stopped
        os.makedirs(folder, exist_ok=True)
        video = ext(src) in VIDEOS
        suffix = ".mp4" if video else ".jpg"
        tmp = os.path.join(folder, f"~lat-{uuid.uuid4().hex[:12]}{suffix}")
        try:
            (self._video if video else self._image)(src, tmp, progress)
            return save_new(tmp, folder, os.path.splitext(os.path.basename(src))[0], suffix)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def _image(self, src, tmp, _):
        im = open_image(src)
        icc = im.info.get("icc_profile") if im.mode in ("RGB", "RGBA", "L", "P") else None
        im = on_white(im)
        if self.h:
            im = ImageOps.mirror(im)
        if self.v:
            im = ImageOps.flip(im)
        im.save(tmp, "JPEG", quality=95, subsampling=0, icc_profile=icc)

    def _video(self, src, tmp, progress):
        info = probe(src)
        filters = ["hflip"] * self.h + ["vflip"] * self.v
        filters.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")  # H.264/H.265 cần kích thước chẵn
        # Video 10-bit (HDR từ iPhone) giữ nguyên 10-bit bằng H.265, còn lại dùng H.264
        codec = (["-c:v", "libx265", "-crf", "20", "-preset", "medium", "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1"]
                 if info["ten_bit"] else ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p"])
        # AAC/MP3 giữ nguyên bản gốc, loại khác đổi sang AAC để máy nào cũng phát được
        audio = ["-c:a", "copy"] if info["audio"] in ("aac", "mp3") else ["-c:a", "aac", "-b:a", "256k"]
        cmd = ffmpeg("-y", "-v", "error", "-i", src, "-map", f"0:{info['index']}", "-map", "0:a:0?", "-map_metadata", "0",
                     "-vf", ",".join(filters), *codec, *audio, "-movflags", "+faststart", "-progress", "pipe:1", tmp)
        with self.lock:
            if self.stopped:
                raise Stopped
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
            self.procs.add(p)
        err = []
        reader = threading.Thread(target=lambda: err.append(p.stderr.read()[-1000:]), daemon=True)
        reader.start()
        try:
            for line in p.stdout:
                m = re.match(rb"out_time_us=(\d+)", line)
                if m and info["duration"]:
                    progress(min(0.99, int(m[1]) / 1e6 / info["duration"]))
            p.wait()
            reader.join()
        finally:
            with self.lock:
                self.procs.discard(p)
        if self.stopped:
            raise Stopped
        if p.returncode:
            raise ValueError(err[0].decode("utf-8", "replace").strip() or f"ffmpeg lỗi {p.returncode}")
