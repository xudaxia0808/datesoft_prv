"""Data cabinet wire constants, persistence and Windows-safe names."""
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path, PureWindowsPath

VERSION = "1.0.0"
DEFAULT = "192.168.1.66"
PORT = 443
# Larger blocks reduce HTTPS request/response latency for single multi-gigabyte
# files, while 8 MiB keeps the service's bounded concurrent request memory sane.
# Older 1.0 clients used 4 MiB.  New servers continue accepting those blocks.
LEGACY_CHUNK = 4 * 1024**2
CHUNK = 8 * 1024**2
HOME = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DataCabinet"
APPID = "DataCabinet/1"


class Problem(Exception):
    pass


def check(ok, text):
    if not ok:
        raise Problem(text)


def display(s, limit=80):
    check(isinstance(s, str), "请填写名称")
    s = s.strip()
    check(0 < len(s) <= limit and not re.search(r'[\x00-\x1f\u202a-\u202e\u2066-\u2069]', s),
          f"请输入 1 至 {limit} 个有效字符")
    return s


def component(s):
    check(isinstance(s, str) and 0 < len(s) <= 255 and s == s.rstrip(" .")
          and not PureWindowsPath(s).is_absolute()
          and not re.search(r'[\\/:*?"<>|\x00-\x1f]', s)
          and not re.match(r'(?i)^(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)', s),
          "包含 Windows 不支持的文件名")
    return s


def relpath(s):
    check(isinstance(s, str) and len(s) <= 2400, "路径过长")
    return "/".join(component(p) for p in s.split("/"))


def linked(path):
    try:
        info = path.lstat()
        return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 1024)
    except FileNotFoundError:
        return False


def safejoin(root, name):
    """External names are relative to one application-controlled directory."""
    p = Path(root)
    check(not linked(p), "不能使用链接目录")
    for item in relpath(name).split("/"):
        p /= item
        check(not linked(p), "不能使用链接文件或目录")
    return p


def files(root):
    root = Path(root).absolute()
    check(root.is_dir() and not linked(root), "请选择有效文件夹")
    def fail(e):
        raise e
    for where, dirs, names in os.walk(root, onerror=fail):
        dirs.sort()
        for d in dirs:
            check(not linked(Path(where) / d), "请选择不含目录链接的数据集")
        for name in sorted(names):
            p = Path(where) / name
            check(not linked(p) and p.is_file(), "请选择不含链接的数据集")
            yield relpath(p.relative_to(root).as_posix()), p


def sha(path, stop=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while buf := f.read(1024**2):
            if stop:
                stop()
            h.update(buf)
    return h.hexdigest()


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except FileNotFoundError:
        return default


def save_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".new")
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False, separators=(',', ':'))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def size(n):
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != 'B' else f"{n} B"
        n /= 1024
