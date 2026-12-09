"""config.yamlの読込・検証・書出し(詳細設計書8.1章)。

重要: HF_HOME/TORCH_HOMEはtorch/open_clipをimportする前に設定する必要があるため、
このモジュールはトップレベルでtorch/open_clipをimportしない(load_clip_model内でのみ
遅延importする)。
"""
from __future__ import annotations

import dataclasses
import os
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

from imgdb.i18n import t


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
class VlmConfig:
    """VLMによる画像の日本語説明文生成(Phase6)。ClipConfigと対のパターン。
    nameはHugging Face repo id。sbintuitions/sarashina2-vision-8b等、日本語ネイティブの
    VLMへこの値だけ変えて切り替えられるようにしてある(describe.py側はQwen系を前提に
    せず、transformersのAutoProcessor/AutoModelForImageTextToText相当のAPIで動かす)。"""
    name: str = "Qwen/Qwen3-VL-8B-Instruct"
    device: Literal["cuda", "cpu"] = "cuda"
    dtype: str = "bfloat16"
    quantization: Literal["none", "int8", "int4"] = "int8"
    max_new_tokens: int = 200
    prompt: str = "この画像の内容を日本語で詳しく、自然な文章で説明してください。"


@dataclass(frozen=True)
class VlmModelPreset:
    """[Phase6拡張] CLI `model list`・GUI設定画面のVLM選択UIで提示する既知モデルの
    1件。disk_gb/vram_gbはHugging Faceのモデルカード・公開済み量子化版のファイルサイズ
    から得た概算値であり、実際の値はtransformers/bitsandbytesのバージョンや実行環境に
    よって変動する(ダウンロード前の判断材料としての目安)。vram_gbのキーはVlmConfig.
    quantizationと同じ "none"/"int8"/"int4"。"""
    repo_id: str
    label: str
    params_b: float
    vision_encoder: str
    note: str
    disk_gb: float
    vram_gb: dict[str, float]


# CLIPと相性の良い(=CLIP系のビジョンエンコーダを採用した、またはCLIPの後継である
# SigLIP系を採用した)VLMと、現行の既定モデル(Qwen3-VL系)の軽量/重量バリエーションを
# 候補として用意する。describe.py・load_vlm_model()はtransformersの
# AutoModelForImageTextToText/AutoProcessor + chat_template方式で動かす前提のため、
# ここには公式にその経路で動作する(trust_remote_code不要の)モデルのみを入れる。
VLM_MODEL_PRESETS: tuple[VlmModelPreset, ...] = (
    VlmModelPreset(
        repo_id="Qwen/Qwen3-VL-2B-Instruct",
        label="Qwen3-VL-2B-Instruct",
        params_b=2.0,
        vision_encoder="Qwen3-VL専用ビジョンエンコーダ",
        note="最軽量。VRAMが少ないGPUでも動かしやすいが、説明文の精度は8B版に劣る。",
        disk_gb=4.5,
        vram_gb={"none": 6.0, "int8": 3.5, "int4": 2.5},
    ),
    VlmModelPreset(
        repo_id="Qwen/Qwen3-VL-4B-Instruct",
        label="Qwen3-VL-4B-Instruct",
        params_b=4.0,
        vision_encoder="Qwen3-VL専用ビジョンエンコーダ",
        note="軽量とバランスの中間。多言語(日本語含む)対応。",
        disk_gb=8.0,
        vram_gb={"none": 9.5, "int8": 5.0, "int4": 3.0},
    ),
    VlmModelPreset(
        repo_id="Qwen/Qwen3-VL-8B-Instruct",
        label="Qwen3-VL-8B-Instruct(既定)",
        params_b=8.0,
        vision_encoder="Qwen3-VL専用ビジョンエンコーダ",
        note="このツールの既定モデル。多言語(日本語含む)対応で精度と速度のバランスが良い。",
        disk_gb=16.0,
        vram_gb={"none": 18.0, "int8": 9.5, "int4": 5.5},
    ),
    VlmModelPreset(
        repo_id="llava-hf/llava-1.5-7b-hf",
        label="LLaVA-1.5-7B",
        params_b=7.06,
        vision_encoder="OpenAI CLIP ViT-L/14-336px(本家CLIPそのもの)",
        note="CLIPのビジョンエンコーダを直接採用した代表的なVLM。LLMが英語中心のため、"
             "日本語説明文の精度・流暢さはQwen3-VL系に劣る可能性がある。",
        disk_gb=14.0,
        vram_gb={"none": 15.5, "int8": 7.7, "int4": 4.7},
    ),
    VlmModelPreset(
        repo_id="llava-hf/llava-v1.6-mistral-7b-hf",
        label="LLaVA-NeXT (Mistral-7B)",
        params_b=7.57,
        vision_encoder="OpenAI CLIP ViT-L/14-336px(本家CLIP、高解像度入力に対応)",
        note="LLaVA-1.5の改良版。LLMが英語中心のため、日本語説明文の精度・流暢さは"
             "Qwen3-VL系に劣る可能性がある。",
        disk_gb=15.0,
        vram_gb={"none": 16.5, "int8": 8.5, "int4": 5.0},
    ),
)


def find_vlm_preset(name: str) -> VlmModelPreset | None:
    """nameがVLM_MODEL_PRESETSのいずれかのrepo_idと一致すれば、そのプリセットを返す。
    一致しない場合(任意のHugging Face repo idを直接指定した場合)はNoneを返す。"""
    for preset in VLM_MODEL_PRESETS:
        if preset.repo_id == name:
            return preset
    return None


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
class SharingConfig:
    """基本設計書21章・詳細設計書8.1章(マルチプロファイル共有、Phase5、計画)。"""
    mode: Literal["owner", "readonly", "collaborative"] = "owner"
    shared_dest: str | None = None
    publish_recheck_delay_seconds: float = 10.0


@dataclass
class AppConfig:
    ssd_root: Path
    clip: ClipConfig = field(default_factory=ClipConfig)
    vlm: VlmConfig = field(default_factory=VlmConfig)
    thumbnail: ThumbnailConfig = field(default_factory=ThumbnailConfig)
    vector_index: VectorIndexConfig = field(default_factory=VectorIndexConfig)
    hashing: HashingConfig = field(default_factory=HashingConfig)
    lifecycle: LifecycleConfig = field(default_factory=LifecycleConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)
    pipeline: PipelineConfig = field(default_factory=PipelineConfig)
    sharing: SharingConfig = field(default_factory=SharingConfig)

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
    raise ConfigError(t("config_path_undetermined"))


def _require(d: dict, path: str):
    cur = d
    for key in path.split("."):
        if not isinstance(cur, dict) or key not in cur:
            raise ConfigError(t("config_missing_required", path=path))
        cur = cur[key]
    return cur


def load_config(path: Path) -> AppConfig:
    """config.yamlを読み込み、HF_HOME/TORCH_HOMEを設定する。
    torch/open_clipをimportする前に呼ぶこと(基本設計7章)。
    検証エラー時はConfigErrorを発生させる(詳細設計書11章)。"""
    if not path.exists():
        raise ConfigError(t("config_yaml_not_found", path=path))
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    ssd_root = Path(_require(raw, "paths.ssd_root"))
    if not ssd_root.exists():
        raise ConfigError(t("config_ssd_root_missing", path=ssd_root))

    clip_raw = raw.get("model", {}).get("clip", {})
    clip = ClipConfig(**{**ClipConfig().__dict__, **clip_raw})
    if clip.device not in ("cuda", "cpu"):
        raise ConfigError(t("config_clip_device_invalid", device=clip.device))

    vlm_raw = raw.get("model", {}).get("vlm", {})
    vlm = VlmConfig(**{**VlmConfig().__dict__, **vlm_raw})
    if vlm.device not in ("cuda", "cpu"):
        raise ConfigError(t("config_vlm_device_invalid", device=vlm.device))
    if vlm.quantization not in ("none", "int8", "int4"):
        raise ConfigError(t("config_vlm_quantization_invalid", quantization=vlm.quantization))

    thumb_raw = raw.get("thumbnail", {})
    thumbnail = ThumbnailConfig(**{**ThumbnailConfig().__dict__, **thumb_raw})
    if thumbnail.format.lower() != "jpeg":
        # imgdb_gui/server.pyの/api/thumbnail/{content_hash}はmedia_type="image/jpeg"を
        # 固定で返すため、他の形式(png等)に変更すると実際のバイト列と不整合になる
        # (コードレビューで発覚)。将来他形式に対応する場合はそちら側も直す必要がある
        raise ConfigError(t("config_thumbnail_format_invalid", format=thumbnail.format))

    vi_raw = dict(raw.get("vector_index", {}))
    thresholds_raw = vi_raw.pop("thresholds", {})
    checkpoint_raw = vi_raw.pop("checkpoint", {})
    thresholds = VectorIndexThresholds(**{**VectorIndexThresholds().__dict__, **thresholds_raw})
    checkpoint = VectorIndexCheckpoint(**{**VectorIndexCheckpoint().__dict__, **checkpoint_raw})
    vector_index = VectorIndexConfig(
        **{**VectorIndexConfig().__dict__, **vi_raw, "thresholds": thresholds, "checkpoint": checkpoint}
    )
    if not (thresholds.flat_max_vectors < thresholds.hnsw_max_vectors):
        raise ConfigError(t("config_thresholds_order"))
    if vector_index.migrate_chunk_size <= 0:
        raise ConfigError(t("config_migrate_chunk_size_invalid"))
    if not (0 < checkpoint.growth_ratio <= 1):
        raise ConfigError(t("config_growth_ratio_invalid"))

    hashing = HashingConfig(**{**HashingConfig().__dict__, **raw.get("hashing", {})})

    lifecycle = LifecycleConfig(**{**LifecycleConfig().__dict__, **raw.get("lifecycle", {})})
    if lifecycle.missing_retention_days <= 0:
        raise ConfigError(t("config_retention_days_invalid"))

    backup_raw = raw.get("backup", {}) or {}
    backup_dest = backup_raw.get("dest")
    backup = BackupConfig(dest=Path(backup_dest) if backup_dest else None)

    pipeline_raw = dict(raw.get("pipeline", {}))
    pipeline = PipelineConfig(**{**PipelineConfig().__dict__, **pipeline_raw})
    for qname, qsize in pipeline.queue_sizes.items():
        if not isinstance(qsize, int) or qsize <= 0:
            raise ConfigError(t("config_queue_size_invalid", qname=qname))

    sharing_raw = raw.get("sharing", {}) or {}
    sharing = SharingConfig(**{**SharingConfig().__dict__, **sharing_raw})
    if sharing.mode not in ("owner", "readonly", "collaborative"):
        raise ConfigError(t("config_sharing_mode_invalid", mode=sharing.mode))
    if sharing.publish_recheck_delay_seconds <= 0:
        raise ConfigError(t("config_sharing_recheck_delay_invalid"))
    if sharing.mode == "collaborative":
        if not sharing.shared_dest:
            raise ConfigError(t("config_sharing_collaborative_missing_dest"))
        # ローカルDBがグローバルID(基本設計書21.3章)へ既に移行済みであることが前提
        # (未移行の場合は自動マージが安全に成立しない)。遅延import(db/metadata.pyは
        # torch等の重い依存を持たないため、load_config()のCLIPを使わないコマンドを
        # 遅くしない原則に抵触しない軽いimport)。
        from imgdb.db.metadata import MetadataDB

        with MetadataDB(ssd_root / "db" / "metadata.db") as check_db:
            if not check_db.is_global_id_migrated():
                raise ConfigError(t("config_sharing_collaborative_not_migrated"))

    cfg = AppConfig(
        ssd_root=ssd_root, clip=clip, vlm=vlm, thumbnail=thumbnail, vector_index=vector_index,
        hashing=hashing, lifecycle=lifecycle, backup=backup, pipeline=pipeline, sharing=sharing,
    )

    # HF_HOME/TORCH_HOMEはtorch importより前に設定する(基本設計書7章)。
    # 読み取り専用プロファイル(基本設計書21章・計画)はssd_root配下が共有ドライブ/
    # クラウド同期フォルダを指す運用を想定しており、各閲覧者のモデルキャッシュを
    # 共有先へ書き込むと容量消費・同期肥大化・書込み競合を招くため、ローカル専用の
    # 固定ディレクトリへリダイレクトし、ssd_root配下には一切書込みしない。
    if sharing.mode == "readonly":
        shared_cache = Path.home() / ".imgdb" / "shared_cache"
        os.environ["HF_HOME"] = str(shared_cache / "huggingface")
        os.environ["TORCH_HOME"] = str(shared_cache / "torch")
        (shared_cache / "huggingface").mkdir(parents=True, exist_ok=True)
        (shared_cache / "torch").mkdir(parents=True, exist_ok=True)
    else:
        os.environ["HF_HOME"] = str(cfg.models_dir / "huggingface")
        os.environ["TORCH_HOME"] = str(cfg.models_dir / "torch")
        (cfg.models_dir / "huggingface").mkdir(parents=True, exist_ok=True)
        (cfg.models_dir / "torch").mkdir(parents=True, exist_ok=True)

    return cfg


def _config_to_raw(cfg: AppConfig) -> dict:
    return {
        "paths": {"ssd_root": str(cfg.ssd_root)},
        "model": {"clip": dict(cfg.clip.__dict__), "vlm": dict(cfg.vlm.__dict__)},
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
        "sharing": dict(cfg.sharing.__dict__),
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
        raise GpuNotAvailableError(t("gpu_not_available"))
    if cfg.device == "cpu":
        import logging
        logging.getLogger("imgdb.config").warning(t("cpu_device_warning"))

    # model.clip.name/pretrainedの妥当性チェックはload_config()では行わない
    # (open_clip/torchのimportはそもそもCLIPを使わないコマンド(drives list等)
    # まで遅くしてしまうため、この遅延チェック方式は意図的な設計)。ここは既に
    # open_clipをimportした直後であり、実際にモデルをロードする直前なので、
    # 追加のimportコスト無しにtypoを明確なエラーへ変換できる。これをしないと、
    # open_clip内部の分かりにくい例外のまま、scan/search実行中に初めて失敗する
    # (コードレビューで発覚)
    if (cfg.name, cfg.pretrained) not in open_clip.list_pretrained():
        raise ConfigError(t("clip_model_invalid", name=cfg.name, pretrained=cfg.pretrained))

    model, _, preprocess = open_clip.create_model_and_transforms(cfg.name, pretrained=cfg.pretrained)
    tokenizer = open_clip.get_tokenizer(cfg.name)
    model = model.to(cfg.device)
    model.eval()
    return model, preprocess, tokenizer


def load_vlm_model(cfg: VlmConfig):
    """[Phase6] VLM(説明文生成)モデルをロードする直前に呼ぶ共通ヘルパー。
    load_clip_model()と同じ方針: cfg.device=='cuda'かつCUDA利用不可ならモデルロードを
    試みずGpuNotAvailableErrorを発生させる。quantizationが'int8'/'int4'の場合はbitsandbytes
    経由で量子化ロードする(VRAMが少ないGPUでも8B級モデルを載せられるようにするため)。
    戻り値は(model, processor)。"""
    import torch  # 遅延import(HF_HOME/TORCH_HOMEは呼び出し前に設定済みである前提)
    from transformers import AutoModelForImageTextToText, AutoProcessor

    if cfg.device == "cuda" and not torch.cuda.is_available():
        raise GpuNotAvailableError(t("gpu_not_available"))
    if cfg.device == "cpu":
        import logging
        logging.getLogger("imgdb.config").warning(t("cpu_device_warning"))

    quantization_config = None
    if cfg.quantization in ("int8", "int4"):
        from transformers import BitsAndBytesConfig

        quantization_config = BitsAndBytesConfig(
            load_in_8bit=cfg.quantization == "int8",
            load_in_4bit=cfg.quantization == "int4",
        )

    model = AutoModelForImageTextToText.from_pretrained(
        cfg.name,
        dtype=getattr(torch, cfg.dtype),
        quantization_config=quantization_config,
        device_map=cfg.device if quantization_config is None else "auto",
    )
    if quantization_config is None:
        model = model.to(cfg.device)
    model.eval()
    processor = AutoProcessor.from_pretrained(cfg.name)
    return model, processor


def vlm_cache_info(name: str) -> dict:
    """[CLI `model status`・GUI設定画面用] 指定したrepo id(VLM_MODEL_PRESETSの候補
    または任意のHugging Face repo id)の重みファイルがローカルのHF_HOMEキャッシュ
    (load_config()が設定済み)にダウンロード済みかどうかと、そのディスク使用量を
    返す。モデル自体はロードしない(GPU/VRAMを使わず、huggingface_hubのキャッシュ
    走査APIのみで判定する軽い処理)。HF_HOMEは作成済みでも、その下のhuggingface_hub
    自身のキャッシュ(hubサブディレクトリ)はまだ1件もダウンロードしていない環境
    では存在せず、scan_cache_dir()がCacheNotFoundを出すため、未ダウンロード扱いに
    読み替える(`model list`を初回セットアップ直後の環境でも使えるようにするため)。"""
    from huggingface_hub import scan_cache_dir
    from huggingface_hub.errors import CacheNotFound

    try:
        cache_info = scan_cache_dir()
    except CacheNotFound:
        return {"downloaded": False, "size_bytes": 0}
    for repo in cache_info.repos:
        if repo.repo_type == "model" and repo.repo_id == name:
            return {"downloaded": True, "size_bytes": repo.size_on_disk}
    return {"downloaded": False, "size_bytes": 0}


def download_vlm_model(name: str) -> None:
    """[CLI `model download`・GUI設定画面用] 指定したrepo idのVLMモデルの重み
    ファイルのみをダウンロードする(GPUへロードしない。describe実行時の初回
    ダウンロードと同じキャッシュ先(HF_HOME、load_config()が設定済み)を使うため、
    ここで取得したファイルはdescribeからもそのまま使われる)。"""
    from huggingface_hub import snapshot_download

    snapshot_download(repo_id=name)


def remove_vlm_model(name: str) -> dict:
    """[CLI `model remove`・GUI設定画面用] ローカルにダウンロード済みの、指定した
    repo idのVLMモデルファイルを削除する。huggingface_hubのキャッシュ管理APIを
    使い、blobs/snapshots/refsを整合性を保ったまま削除する(手動でのフォルダ削除は
    壊れたキャッシュ状態を残すおそれがあるため避ける)。vlm_cache_info()と同様、
    hubキャッシュがまだ存在しない環境ではCacheNotFoundを「何も削除するものがない」
    に読み替える。"""
    from huggingface_hub import scan_cache_dir
    from huggingface_hub.errors import CacheNotFound

    try:
        cache_info = scan_cache_dir()
    except CacheNotFound:
        return {"removed": False, "size_bytes": 0}
    for repo in cache_info.repos:
        if repo.repo_type == "model" and repo.repo_id == name:
            size_bytes = repo.size_on_disk
            strategy = cache_info.delete_revisions(*(rev.commit_hash for rev in repo.revisions))
            strategy.execute()
            return {"removed": True, "size_bytes": size_bytes}
    return {"removed": False, "size_bytes": 0}


def set_vlm_model(path: Path, cfg: AppConfig, name: str) -> AppConfig:
    """[CLI `model use`・GUI設定画面用] 説明文生成に使うVLMのrepo idをconfig.yaml
    へ永続化する(モデル自体のダウンロードは行わない。未ダウンロードのまま使うと
    describe実行時にそこで自動ダウンロードされる、既存の挙動に委ねる)。"""
    new_cfg = dataclasses.replace(cfg, vlm=dataclasses.replace(cfg.vlm, name=name))
    write_config(path, new_cfg)
    return new_cfg
