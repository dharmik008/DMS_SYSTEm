"""
storage.py  -  Photos ko uploads/ folder me save / read / delete karne ke chhote helpers.
Photos ke liye koi public URL nahi hai; sirf login ke baad app ke andar se milti hain.
"""
import shutil
from pathlib import Path

from . import config


def full_path(key: str) -> Path:
    """'original/INS-.../abc.jpg' -> asli disk path. Folder se bahar jane wali key reject."""
    root = config.UPLOAD_DIR.resolve()
    path = (root / key).resolve()
    if root != path and root not in path.parents:
        raise ValueError("Invalid storage key")
    return path


def save(key: str, data: bytes) -> str:
    path = full_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return key


def read(key: str) -> bytes:
    return full_path(key).read_bytes()


def remove(key) -> None:
    if key:
        full_path(key).unlink(missing_ok=True)


def remove_folder(prefix: str) -> None:
    shutil.rmtree(full_path(prefix), ignore_errors=True)
