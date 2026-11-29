"""ドライブのvolume_guid解決(詳細設計書8.7章)。ctypes経由、追加パッケージ・管理者権限不要。"""
from __future__ import annotations

import ctypes
import string


def get_volume_guid(drive_letter: str) -> str | None:
    """drive_letter(例: "D:\\\\")に対し \\\\?\\Volume{GUID}\\ 形式の文字列を返す。
    対象ドライブが存在しない場合はNoneを返す。"""
    if not drive_letter.endswith("\\"):
        drive_letter = drive_letter + "\\"
    buf = ctypes.create_unicode_buffer(100)
    ok = ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(
        ctypes.c_wchar_p(drive_letter), buf, ctypes.c_uint(len(buf))
    )
    if not ok:
        return None
    return buf.value


def list_mounted_drives() -> dict[str, str]:
    """A:〜Z:を走査し、{ドライブレター: volume_guid} の辞書を返す(未使用のレターはスキップ)。"""
    result: dict[str, str] = {}
    bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    for i, letter in enumerate(string.ascii_uppercase):
        if not (bitmask >> i) & 1:
            continue
        drive = f"{letter}:\\"
        guid = get_volume_guid(drive)
        if guid:
            result[f"{letter}:"] = guid
    return result
