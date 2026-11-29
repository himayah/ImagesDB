"""decode→thumbnail→pHash→EXIF(詳細設計書8.4章)。FeatureWorker(ThreadPoolExecutor)から呼ぶ。"""
from __future__ import annotations

import io

import imagehash
from PIL import ExifTags, Image

from imgdb.config import ThumbnailConfig
from imgdb.pipeline.items import PipelineItem


class CorruptImageError(Exception):
    pass


def _read_exif(img: Image.Image) -> dict:
    exif = {}
    try:
        raw = img.getexif()
        tag_map = {v: k for k, v in ExifTags.TAGS.items()}
        dt_tag = tag_map.get("DateTimeOriginal") or tag_map.get("DateTime")
        if dt_tag and dt_tag in raw:
            value = raw[dt_tag]
            # "YYYY:MM:DD HH:MM:SS" -> ISO8601
            try:
                import datetime as dt

                parsed = dt.datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
                exif["taken_at"] = parsed.isoformat()
            except ValueError:
                pass
        model_tag = tag_map.get("Model")
        if model_tag and model_tag in raw:
            exif["camera"] = str(raw[model_tag])
    except Exception:
        pass
    return exif


def process(item: PipelineItem, thumb_cfg: ThumbnailConfig) -> PipelineItem:
    """item.raw_bytesをデコードし、thumbnail/phash/width/height/exifを埋める。
    item.clip_input にPIL.Image(RGB変換済み)を保持し、embedding workerのpreprocessに渡す。
    破損画像はCorruptImageErrorを発生させる(呼び出し側がWARNINGでスキップする、9章)。"""
    try:
        img = Image.open(io.BytesIO(item.raw_bytes))
        img.load()
    except Exception as e:
        raise CorruptImageError(f"{item.raw.rel_path}: {e}") from e

    item.width, item.height = img.size
    item.exif = _read_exif(img)

    rgb = img.convert("RGB")

    item.phash = str(imagehash.phash(rgb))

    thumb = rgb.copy()
    thumb.thumbnail((thumb_cfg.long_edge, thumb_cfg.long_edge))
    buf = io.BytesIO()
    thumb.save(buf, format=thumb_cfg.format.upper(), quality=thumb_cfg.quality)
    item.thumbnail = buf.getvalue()

    item.clip_input = rgb
    item.raw_bytes = None  # 以降不要、メモリを早期に解放
    return item
