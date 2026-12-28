"""Verified page checkpoints for the managed, local PaddleOCR workspace only."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import stat
import tempfile


def _linked(path: Path) -> bool:
    # pathlib.is_junction() is not available on every supported Python.
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                               & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _check_root(path: Path):
    if _linked(path):
        raise ValueError("识别缓存目录不应为链接")
    if not path.exists():
        return
    for item in path.iterdir():
        if _linked(item) or not (item.name in {".profile", ".DS_Store", "Thumbs.db"} and item.is_file() or
                                 re.fullmatch(r"page-\d{3,}", item.name) and item.is_dir()):
            raise ValueError("识别缓存含有额外文件，已保留原目录，请检查缓存位置")


def _asset_digest(folder: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if _linked(path):
            raise ValueError("识别缓存含外部链接")
        if not path.is_file() or path.name == ".complete":
            continue
        digest.update(path.relative_to(folder).as_posix().encode("utf-8") + b"\0")
        with path.open("rb") as stream:
            for data in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(data)
        digest.update(b"\0")
    return digest.hexdigest()


def _swap(source: Path, target: Path):
    """Both directories belong to the generated cache on the same volume."""
    if _linked(target) or _linked(source):
        raise ValueError("无法使用链接目录作为识别缓存")
    if target.name in ("official", ".ocr-pending"):
        _check_root(target)
        _check_root(source)
    if not target.exists():
        source.rename(target)
        return
    # Keep the old result intact until the complete replacement is on disk.
    import shutil
    backup = Path(tempfile.mkdtemp(prefix=".ocr-previous-", dir=target.parent))
    try:
        target.rename(backup / "saved")
        try:
            source.rename(target)
        except BaseException:
            (backup / "saved").rename(target)
            raise
    except BaseException:
        if not (backup / "saved").exists():
            backup.rmdir()
        raise
    shutil.rmtree(backup, ignore_errors=True)


class PageCheckpoints:
    """Use only within the application's documents/<hash>/assets/official.

    Model output for the in-progress run stays separate from published pages.
    Only a consecutive, validated prefix may be reused after interruption.
    """

    def __init__(self, output: Path, pdf: Path, parser, *, force: bool, count: int | None = None):
        if output.name != "official" or output.parent.name != "assets":
            raise ValueError("断点续识仅适用于应用识别缓存")
        output.parent.mkdir(parents=True, exist_ok=True)
        self.output = output
        self.pending = output.with_name(".ocr-pending")
        if _linked(output.parent):
            raise ValueError("识别缓存目录不应为链接")
        _check_root(output)
        _check_root(self.pending)
        profile = [1, parser.cache_signature(), parser.device, parser.model_dir, parser.vl_server_url,
                   parser.layout_merge_bboxes_mode, parser.page_batch_size]
        digest = hashlib.sha256(json.dumps(profile, default=str, sort_keys=True).encode())
        with pdf.open("rb") as stream:
            for data in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(data)
        self.key = digest.hexdigest()
        self.published = []
        # Changing the selected range or HTML parser need not reload weights.
        # An unfinished forced run takes precedence over an older publication.
        if not force and count and not self.pending.exists() and self._matches(output):
            for n in range(1, count + 1):
                page = self.load(n, published=True)
                if page is None:
                    self.published.clear()
                    break
                self.published.append(page)
            if self.published:
                return
        if force or not self._matches(self.pending):
            with tempfile.TemporaryDirectory(dir=output.parent, prefix=".ocr-start-") as directory:
                work = Path(directory) / "work"
                work.mkdir()
                (work / ".profile").write_text(self.key, encoding="ascii")
                _swap(work, self.pending)

    def _matches(self, directory):
        try:
            return (directory / ".profile").read_bytes() == self.key.encode("ascii")
        except OSError:
            return False

    def _page(self, number):
        return self.pending / f"page-{number:03d}"

    def load(self, number, *, published=False):
        folder = self.output / self._page(number).name if published else self._page(number)
        try:
            if _linked(folder) or _linked(folder / ".complete"):
                return None
            marker = (folder / ".complete").read_text("ascii")
            if marker != f"{self.key}:{number}:{_asset_digest(folder)}":
                return None
            metadata, = folder.glob("*.json")
            markdown, = folder.glob("*.md")
            raw = json.loads(metadata.read_text("utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("res", raw).get("parsing_res_list"), list):
                return None
            return raw, markdown.read_text("utf-8"), folder
        except (OSError, ValueError, AttributeError):
            return None

    def store(self, number, source):
        digest = _asset_digest(source)
        (source / ".complete").write_text(f"{self.key}:{number}:{digest}", encoding="ascii")
        folder = self._page(number)
        _swap(source, folder)
        return folder

    def publish(self):
        _swap(self.pending, self.output)
