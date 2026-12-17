"""Bound CPU-heavy image work without blocking the server event loop."""

import asyncio
import os
import threading
from collections.abc import Callable
from io import BytesIO

from PIL import Image, ImageOps
from pillow_heif import HeifImageFile, register_heif_opener

from homebox_companion.ai.images import DEFAULT_JPEG_QUALITY, DEFAULT_MAX_DIMENSION

# Keep one native decoder active even when the caller disconnects.
_heif_lock = threading.Lock()
register_heif_opener(decode_threads=1, thumbnails=False, depth_images=False, aux_images=False)
HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"}


def gallery_preview(data: bytes) -> bytes:
    """Return a small JPEG without changing the saved file."""
    if is_heif(data):
        data = decode_heif(data, preview=True)
    with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP", "GIF"]) as image:
        if image.width * image.height > 52_000_000:
            raise ValueError("Photo exceeds the pixel limit")
        image.thumbnail((480, 480))
        ImageOps.exif_transpose(image, in_place=True)
        with BytesIO() as output, image.convert("RGB") as rgb:
            rgb.save(output, format="JPEG", quality=85)
            return output.getvalue()


def is_heif(data: bytes) -> bool:
    return data[4:8] == b"ftyp" and data[8:12] in HEIF_BRANDS


def decode_heif(data: bytes, *, preview: bool = False) -> bytes:
    """Decode the primary image. Only the vision copy uses JPEG."""
    try:
        with _heif_lock, HeifImageFile(BytesIO(data)) as photo:
            if photo.width * photo.height > 52_000_000:
                raise ValueError("HEIF image exceeds the pixel limit")
            photo.load()
            if not preview:
                return data
            photo.thumbnail((DEFAULT_MAX_DIMENSION, DEFAULT_MAX_DIMENSION))
            ImageOps.exif_transpose(photo, in_place=True)
            with BytesIO() as output, photo.convert("RGB") as rgb:
                rgb.save(output, format="JPEG", quality=DEFAULT_JPEG_QUALITY)
                return output.getvalue()
    except (
        OSError,
        EOFError,
        SyntaxError,
        RuntimeError,
        ValueError,
        OverflowError,
        Image.DecompressionBombError,
    ) as error:
        raise ValueError("Invalid HEIF image") from error


_semaphore: asyncio.Semaphore | None = None
_loop: asyncio.AbstractEventLoop | None = None


async def run_image_processing[T](operation: Callable[..., T], *args: object) -> T:
    """Share one compression budget per loop, including cancelled requests."""
    global _semaphore, _loop
    loop = asyncio.get_running_loop()
    if _loop is not loop or _semaphore is None:
        _loop = loop
        _semaphore = asyncio.Semaphore(os.cpu_count() or 4)
    semaphore = _semaphore
    await semaphore.acquire()
    task = asyncio.create_task(asyncio.to_thread(operation, *args))

    def completed(work: asyncio.Task[T]) -> None:
        semaphore.release()
        # A disconnected request may no longer be awaiting the worker.
        if not work.cancelled():
            work.exception()

    task.add_done_callback(completed)
    # Cancellation cannot stop a running thread. Keep its slot until completion.
    return await asyncio.shield(task)
