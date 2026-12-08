"""VLMによる画像の日本語説明文生成(詳細設計書8.8章・計画、Phase6)。"""
from __future__ import annotations

from pathlib import Path

from imgdb.config import VlmConfig, load_vlm_model


def generate_caption(image_path: Path, cfg: VlmConfig) -> str:
    """image_pathの画像についてcfg.promptで指示した日本語説明文を生成する。
    CLIからの単発呼び出しを想定し、呼び出しごとにモデルをロードする(search text/image
    コマンドと同じ流儀。頻繁な一括生成が必要になった場合は常駐プロセス化を検討する)。"""
    import torch
    from PIL import Image

    model, processor = load_vlm_model(cfg)
    image = Image.open(image_path).convert("RGB")

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "image", "image": image},
                {"type": "text", "text": cfg.prompt},
            ],
        }
    ]
    inputs = processor.apply_chat_template(
        messages, tokenize=True, add_generation_prompt=True,
        return_dict=True, return_tensors="pt",
    ).to(model.device)

    with torch.no_grad():
        output_ids = model.generate(**inputs, max_new_tokens=cfg.max_new_tokens)
    # 入力トークン分を除いた、生成部分のみをデコードする
    generated = output_ids[:, inputs["input_ids"].shape[1]:]
    text = processor.batch_decode(generated, skip_special_tokens=True)[0]
    return text.strip()
