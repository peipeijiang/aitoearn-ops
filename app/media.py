from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import os
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from PIL import Image
from imageio_ffmpeg import get_ffmpeg_exe


VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


@dataclass(frozen=True)
class StagedUpload:
    temp_path: Path
    original_filename: str
    mime_type: str
    media_type: str
    extension: str
    size_bytes: int
    sha256: str


def safe_original_filename(name: str | None) -> str:
    value = Path(name or "upload").name
    return value.replace("\x00", "")[:240] or "upload"


async def stage_upload(
    source: BinaryIO,
    original_filename: str,
    provided_mime: str | None,
    data_dir: Path,
    max_bytes: int,
) -> StagedUpload:
    original = safe_original_filename(original_filename)
    extension = Path(original).suffix.lower()
    if extension not in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS:
        guessed, _ = mimetypes.guess_type(original)
        if guessed and guessed.startswith("video/"):
            media_type = "video"
        elif guessed and guessed.startswith("image/"):
            media_type = "image"
        else:
            raise ValueError("只支持 MP4/MOV/M4V/WebM 视频或 JPG/PNG/WebP/GIF 图片")
    elif extension in VIDEO_EXTENSIONS:
        media_type = "video"
    else:
        media_type = "image"

    temp_dir = data_dir / ".upload-tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    temp_path = temp_dir / f"{uuid.uuid4().hex}.part"
    digest = hashlib.sha256()
    size = 0
    try:
        with temp_path.open("wb") as output:
            while True:
                chunk = await asyncio.to_thread(source.read, 1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError("文件超过允许的最大体积")
                digest.update(chunk)
                output.write(chunk)
        if size == 0:
            raise ValueError("文件为空")
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise

    mime_type = provided_mime or mimetypes.guess_type(original)[0] or "application/octet-stream"
    return StagedUpload(
        temp_path=temp_path,
        original_filename=original,
        mime_type=mime_type,
        media_type=media_type,
        extension=extension,
        size_bytes=size,
        sha256=digest.hexdigest(),
    )


async def inspect_media(
    path: Path,
    media_type: str,
    thumbnail_path: Path,
) -> tuple[int | None, int | None, float | None]:
    if media_type == "image":
        try:
            with Image.open(path) as image:
                width, height = image.size
            return width, height, None
        except Exception:
            return None, None, None

    width = height = None
    duration = None
    try:
        proc = await asyncio.create_subprocess_exec(
            get_ffmpeg_exe(),
            "-hide_banner",
            "-i",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        detail = stderr.decode("utf-8", "replace")
        duration_match = re.search(
            r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", detail
        )
        if duration_match:
            hours, minutes, seconds = duration_match.groups()
            duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
        size_match = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", detail)
        if size_match:
            width, height = map(int, size_match.groups())
    except Exception:
        pass

    try:
        proc = await asyncio.create_subprocess_exec(
            get_ffmpeg_exe(),
            "-y",
            "-ss",
            "0.6",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            "scale='min(960,iw)':-2",
            "-q:v",
            "3",
            str(thumbnail_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.communicate()
        if proc.returncode != 0:
            thumbnail_path.unlink(missing_ok=True)
    except Exception:
        thumbnail_path.unlink(missing_ok=True)

    return width, height, duration


async def extract_video_frames(
    path: Path,
    frame_dir: Path,
    stem: str,
    duration: float | None,
    count: int = 5,
) -> list[Path]:
    frame_dir.mkdir(parents=True, exist_ok=True)
    existing = sorted(frame_dir.glob(f"{stem}-frame-*.jpg"))
    if len(existing) >= min(count, 3):
        return existing[:count]

    for item in existing:
        item.unlink(missing_ok=True)

    safe_duration = max(float(duration or 0), 0.8)
    frame_count = max(1, min(count, int(safe_duration / 0.8) or 1))
    fps = frame_count / safe_duration
    pattern = frame_dir / f"{stem}-frame-%02d.jpg"
    try:
        proc = await asyncio.create_subprocess_exec(
            get_ffmpeg_exe(),
            "-y",
            "-i",
            str(path),
            "-vf",
            f"fps={fps:.6f},scale='min(720,iw)':-2",
            "-frames:v",
            str(frame_count),
            "-q:v",
            "4",
            str(pattern),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.communicate()
    except Exception:
        pass
    return sorted(frame_dir.glob(f"{stem}-frame-*.jpg"))[:count]


def commit_media(
    upload: StagedUpload,
    media_dir: Path,
    thumbnail_dir: Path,
) -> tuple[str, str | None]:
    media_dir.mkdir(parents=True, exist_ok=True)
    thumbnail_dir.mkdir(parents=True, exist_ok=True)
    stored_filename = f"{upload.sha256[:24]}{upload.extension}"
    target = media_dir / stored_filename
    if target.exists():
        upload.temp_path.unlink(missing_ok=True)
    else:
        os.replace(upload.temp_path, target)

    thumbnail_filename = None
    if upload.media_type == "image":
        thumbnail_filename = f"{upload.sha256[:24]}.jpg"
        thumb = thumbnail_dir / thumbnail_filename
        try:
            with Image.open(target) as image:
                image.seek(0)
                preview = image.convert("RGB")
                preview.thumbnail((960, 960))
                preview.save(thumb, "JPEG", quality=82, optimize=True)
        except Exception:
            thumb.unlink(missing_ok=True)
            thumbnail_filename = None
    return stored_filename, thumbnail_filename

