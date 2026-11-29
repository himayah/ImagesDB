"""config.yamlの読込・検証・書出し(詳細設計書8.1章)。

重要: HF_HOME/TORCH_HOMEはtorch/open_clipをimportする前に設定する必要があるため、
このモジュールはトップレベルでtorch/open_clipをimportしない(load_clip_model内でのみ
遅延importする)。
"""
from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml


class ConfigError(Exception):
    pass


class GpuNotAvailableError(Exception):
    pass


@dataclass
class ClipConfig:
    name: str = "ViT-B-32"
    pretrained: str = "laion2b_s34b_b79k"
    device: Literal["cuda", "cpu"] = "cuda"
    batch_size: int = 128
    max_wait_ms: int = 200
    warmup_batches: int = 3


@dataclass
class ThumbnailConfig:
    long_edge: int = 256
    format: str = "jpeg"
    quality: int = 85


@dataclass
class VectorIndexThresholds:
    flat_max_vectors: int = 1_000_000
    hnsw_max_vectors: int = 5_000_000


@dataclass
class VectorIndexCheckpoint:
    every_n_vectors: int = 5000
    every_seconds: int = 300
    # checkpointは毎回インデックス全体を書き直すため、件数を常にevery_n_vectors固定
    # のまま増やし続けると、インデックスが大きくなるほど累積の書込み量がO(件数^2)で
    # 増大する(コードレビューで発覚、160万件規模では数百GBに達する計算)。
    # インデックスが大きくなるにつれて、次のcheckpointまでの間隔を現在件数の
    # growth_ratio倍まで広げることでO(件数)に抑える(下限はevery_n_vectorsのまま)。
    growth_ratio: float = 0.02


@dataclass
class VectorIndexConfig:
    backend: str = "faiss"
    thresholds: VectorIndexThresholds = field(default_factory=VectorIndexThresholds)
    migrate_chunk_size: int = 100_000
    hnsw: dict = field(default_factory=lambda: {"M": 32, "ef_construction": 200, "ef_search": 64})
    ivf_pq: dict = field(default_factory=lambda: {"nlist": 4096, "m": 64, "nbits": 8})
    checkpoint: VectorIndexCheckpoint = field(default_factory=VectorIndexCheckpoint)


@dataclass
class HashingConfig:
    content_hash_algo: str = "blake3"
    phash_hash_size: int = 8


@dataclass
class LifecycleConfig:
    missing_retention_days: int = 90


@dataclass
class BackupConfig:
    dest: Path | None = None


@dataclass
class PipelineConfig:
    reader_threads: int = 1
    feature_backend: Literal["thread", "process"] = "thread"
    feature_workers: int = 6
    queue_sizes: dict = field(default_factory=lambda: {"raw_bytes": 50, "feature": 256, "embedding": 1000})


@dataclass
class AppConfig:
    ssd_root: Path
    clip: ClipConfig = field(default_factory=ClipConfig)
    thumbnail: ThumbnailConfig = field(default_factory=ThumbnailConfig)
    vector_index: VectorIndexConfig = field(default_factory=VectorIndexConfig)
    hashing: HashingConfig = field(default_factory=HashingConfig)
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)
    pipeline: PipelineConfig = field(default_factory=PipelineConfig)

    # ディレクトリ構成(基本設計書7章)
    @property
    def db_dir(self) -> Path:
        return self.ssd_root / "db"

    @property
    def metadata_db_path(self) -> Path:
        return self.db_dir / "metadata.db"

    @property
    def thumbnails_db_path(self) -> Path:
        return self.db_dir / "thumbnails.db"

    @property
    def index_dir(self) -> Path:
        return self.ssd_root / "index"

    @property
    def models_dir(self) -> Path:
        return self.ssd_root / "models"

    @property
    def logs_dir(self) -> Path:
        return self.ssd_root / "logs"

    @property
    def lock_path(self) -> Path:
        return self.ssd_root / "imgdb.lock"


def resolve_config_path(explicit: Path | None) -> Path:
    """config.yamlの場所を優先順位で決定する(詳細設計書10.0.1章)。
    1. explicit(--configで明示) 2. 環境変数IMGDB_CONFIG 3. カレントディレクトリの.\\config.yaml"""
    if explicit is not None:
        return explicit
    env = os.environ.get("IMGDB_CONFIG")
    if env:
        return Path(env)
    cwd_config = Path.cwd() / "config.yaml"
    if cwd_config.exists():
        return cwd_config
    raise ConfigError(
        "config.yamlの場所が決定できません。--configを指定するか、IMGDB_CONFIG環境変数を"
        "設定するか、config.yamlのあるディレクトリで実行してください。"
    )


def _require(d: dict, path: str):
    cur = d
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            raise ConfigError(f"config.yamlに必須項目 '{path}' がありません")
        cur = cur[key]
    return cur


def load_config(path: Path) -> AppConfig:
    """config.yamlを読み込み、HF_HOME/TORCH_HOMEを設定する。
    torch/open_clipをimportする前に呼ぶこと(基本設計7章)。
    検証エラー時はConfigErrorを発生させる(詳細設計書11章)。"""
    if not path.exists():
        raise ConfigError(f"config.yamlが見つかりません: {path}")
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    ssd_root = Path(_require(raw, "paths.ssd_root"))
    if not ssd_root.exists():
        raise ConfigError(
            f"paths.ssd_root が存在しません: {ssd_root}。"
            "フォルダを作成してから再実行してください。"
        )

    clip_raw = raw.get("model", {}).get("clip", {})
    clip = ClipConfig(**{**ClipConfig().__dict__, **clip_raw})
    if clip.device not in ("cuda", "cpu"):
        raise ConfigError(f"model.clip.device は 'cuda' か 'cpu' である必要があります: {clip.device}")

    thumb_raw = raw.get("thumbnail", {})
    thumbnail = ThumbnailConfig(**{**ThumbnailConfig().__dict__, **thumb_raw})
    if thumbnail.format.lower() != "jpeg":
        # imgdb_gui/server.pyの/api/thumbnail/{content_hash}はmedia_type="image/jpeg"を
        # 固定で返すため、他の形式(png等)に変更すると実際のバイト列と不整合になる
        # (コードレビューで発覚)。将来他形式に対応する場合はそちら側も直す必要がある
        raise ConfigError(f"thumbnail.format は現在 'jpeg' のみ対応しています: {thumbnail.format}")

    vi_raw = dict(raw.get("vector_index", {}))
    thresholds_raw = vi_raw.pop("thresholds", {})
    checkpoint_raw = vi_raw.pop("checkpoint", {})
    thresholds = VectorIndexThresholds(**{**VectorIndexThresholds().__dict__, **thresholds_raw})
    checkpoint = VectorIndexCheckpoint(**{**VectorIndexCheckpoint().__dict__, **checkpoint_raw})
    vector_index = VectorIndexConfig(
        **{**VectorIndexConfig().__dict__, **vi_raw, "thresholds": thresholds, "checkpoint": checkpoint}
    )
    if not (thresholds.flat_max_vectors < thresholds.hnsw_max_vectors):
        raise ConfigError("vector_index.thresholds.flat_max_vectors は hnsw_max_vectors より小さい必要があります")
    if vector_index.migrate_chunk_size <= 0:
        raise ConfigError("vector_index.migrate_chunk_size は正の整数である必要があります")
    if not (0 < checkpoint.growth_ratio <= 1):
        raise ConfigError("vector_index.checkpoint.growth_ratio は0より大きく1以下である必要があります")

    hashing = HashingConfig(**{**HashingConfig().__dict__, **raw.get("hashing", {})})

    lifecycle = LifecycleConfig(**{**LifecycleConfig().__dict__, **raw.get("lifecycle", {})})
    if lifecycle.missing_retention_days <= 0:
        raise ConfigError("lifecycle.missing_retention_days は正の整数である必要があります")

    backup_raw = raw.get("backup", {}) or {}
    backup_dest = backup_raw.get("dest")
    backup = BackupConfig(dest=Path(backup_dest) if backup_dest else None)

    pipeline_raw = dict(raw.get("pipeline", {}))
    pipeline = PipelineConfig(**{**PipelineConfig().__dict__, **pipeline_raw})
    for qname, qsize in pipeline.queue_sizes.items():
        if not isinstance(qsize, int) or qsize <= 0:
            raise ConfigError(f"pipeline.queue_sizes.{qname} は正の整数である必要があります")

    cfg = AppConfig(
        ssd_root=ssd_root, clip=clip, thumbnail=thumbnail, vector_index=vector_index,
        hashing=hashing, lifecycle=lifecycle, backup=backup, pipeline=pipeline,
    )

    # HF_HOME/TORCH_HOMEはtorch importより前に設定する(基本設計書7章)
    os.environ["HF_HOME"] = str(cfg.models_dir / "huggingface")
    os.environ["TORCH_HOME"] = str(cfg.models_dir / "torch")
    (cfg.models_dir / "huggingface").mkdir(parents=True, exist_ok=True)
    (cfg.models_dir / "torch").mkdir(parents=True, exist_ok=True)

    return cfg


def _config_to_raw(cfg: AppConfig) -> dict:
    return {
        "paths": {"ssd_root": str(cfg.ssd_root)},
        "model": {"clip": dict(cfg.clip.__dict__)},
        "thumbnail": dict(cfg.thumbnail.__dict__),
        "hashing": dict(cfg.hashing.__dict__),
        "vector_index": {
            "backend": cfg.vector_index.backend,
            "thresholds": dict(cfg.vector_index.thresholds.__dict__),
            "migrate_chunk_size": cfg.vector_index.migrate_chunk_size,
            "hnsw": cfg.vector_index.hnsw,
            "ivf_pq": cfg.vector_index.ivf_pq,
            "checkpoint": dict(cfg.vector_index.checkpoint.__dict__),
        },
        "lifecycle": dict(cfg.lifecycle.__dict__),
        "backup": {"dest": str(cfg.backup.dest) if cfg.backup.dest else None},
        "pipeline": dict(cfg.pipeline.__dict__),
    }


def write_config(path: Path, cfg: AppConfig) -> None:
    """[詳細設計書8.1章・Rev.7] AppConfigの内容をconfig.yamlへtmp+os.replaceで
    アトミックに書き出す。書込み中の強制終了で中途半端なYAMLが残らないようにするため、
    同じディレクトリ内に一時ファイルを作ってから os.replace で正式名へ置き換える。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = _config_to_raw(cfg)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".config_", suffix=".yaml.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False)
        os.replace(tmp_name, path)
    except BaseException:
        with suppress(OSError):
            os.remove(tmp_name)
        raise


def load_clip_model(cfg: ClipConfig):
    """[詳細設計書8.1章・Rev.4] CLIPモデルをロードする直前に呼ぶ共通ヘルパー。
    cfg.device=='cuda'かつCUDA利用不可ならGpuNotAvailableErrorを発生させ、
    モデルロードを試みずに即座に失敗させる。cfg.device=='cpu'明示時は警告ログのみで続行する。
    """
    import torch  # 遅延import(HF_HOME/TORCH_HOMEは呼び出し前に設定済みである前提)
    import open_clip

    if cfg.device == "cuda" and not torch.cuda.is_available():
        raise GpuNotAvailableError(
            "device='cuda' が指定されていますが、CUDAが利用できません。"
            "'python -c \"import torch; print(torch.cuda.is_available())\"' で確認してください。"
        )
    if cfg.device == "cpu":
        import logging
        logging.getLogger("imgdb.config").warning(
            "model.clip.device='cpu' が指定されています。GPUを使わないため処理が著しく遅くなります。"
        )

    # model.clip.name/pretrainedの妥当性チェックはload_config()では行わない
    # (open_clip/torchのimportはそもそもCLIPを使わないコマンド(drives list等)
    # まで遅くしてしまうため、この遅延チェック方式は意図的な設計)。ここは既に
    # open_clipをimportした直後であり、実際にモデルをロードする直前なので、
    # 追加のimportコスト無しにtypoを明確なエラーへ変換できる。これをしないと、
    # open_clip内部の分かりにくい例外のまま、scan/search実行中に初めて失敗する
    # (コードレビューで発覚)
    if (cfg.name, cfg.pretrained) not in open_clip.list_pretrained():
        raise ConfigError(
            f"model.clip.name/pretrained の組み合わせが無効です: {cfg.name!r}, {cfg.pretrained!r}。"
            "open_clip.list_pretrained() に含まれる組み合わせを指定してください。"
        )

    model, _, preprocess = open_clip.create_model_and_transforms(cfg.name, pretrained=cfg.pretrained)
    tokenizer = open_clip.get_tokenizer(cfg.name)
    model = model.to(cfg.device)
    model.eval()
    return model, preprocess, tokenizer
