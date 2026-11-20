"""Pinned public Whisper base download, verified before it is installed locally."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from urllib.parse import urlparse

import requests
from analysis_jobs import AnalysisCancelled


MODEL_URL = "https://www.modelscope.cn/models/Systran/faster-whisper-base/resolve/master/"
MODEL_SHA256 = "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"
MODEL_BYTES = 145_217_532
METADATA = ("config.json", "tokenizer.json", "vocabulary.txt")


def download_whisper_base(root: Path, progress, cancel_event) -> dict:
    root = Path(root).resolve()
    target = root / "models" / "whisper-base"
    stage = root / "work" / "whisper-base-download"
    target.mkdir(parents=True, exist_ok=True)
    stage.mkdir(parents=True, exist_ok=True)
    files = list(METADATA) + ["model.bin"]
    for filename in files:
        if cancel_event.is_set():
            raise AnalysisCancelled("Whisper 模型下载已取消；正式模型目录未替换。")
        url = MODEL_URL + filename
        temporary = stage / f"{filename}.part"
        staged = stage / filename
        digest = hashlib.sha256()
        written = 0
        try:
            with requests.get(
                url,
                headers={"User-Agent": "FoodMapLocal/1.0", "Accept": "application/octet-stream"},
                stream=True,
                allow_redirects=True,
                timeout=(15, 60),
            ) as response:
                parsed = urlparse(response.url)
                if parsed.scheme != "https" or not (parsed.hostname == "modelscope.cn" or (parsed.hostname or "").endswith(".modelscope.cn")):
                    raise RuntimeError("模型下载被重定向到非 ModelScope HTTPS 地址，已拒绝。")
                response.raise_for_status()
                content_length = response.headers.get("Content-Length")
                if filename == "model.bin" and content_length and int(content_length) != MODEL_BYTES:
                    raise RuntimeError("模型文件大小与官方 Whisper base 发布记录不符，已拒绝。")
                with temporary.open("wb") as handle:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if cancel_event.is_set():
                            raise AnalysisCancelled("Whisper 模型下载已取消；正式模型目录未替换。")
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > (160_000_000 if filename == "model.bin" else 8_000_000):
                            raise RuntimeError(f"模型文件 {filename} 超过允许大小，已拒绝。")
                        handle.write(chunk)
                        digest.update(chunk)
                        if filename == "model.bin" and written % (16 * 1024 * 1024) < len(chunk):
                            progress("model-download", f"正在下载并校验 Whisper base：{written // (1024 * 1024)} / 139 MB")
                    handle.flush()
                    os.fsync(handle.fileno())
            if written < 1_000:
                raise RuntimeError(f"模型文件 {filename} 内容为空或不完整。")
            if filename == "model.bin" and (written != MODEL_BYTES or digest.hexdigest() != MODEL_SHA256):
                raise RuntimeError("Whisper base SHA-256 校验失败；损坏文件不会启用。")
            os.replace(temporary, staged)
        finally:
            temporary.unlink(missing_ok=True)

    try:
        config = json.loads((stage / "config.json").read_text(encoding="utf-8"))
        tokenizer = json.loads((stage / "tokenizer.json").read_text(encoding="utf-8"))
        vocabulary = (stage / "vocabulary.txt").read_text(encoding="utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Whisper 模型元数据检查失败：{exc}") from None
    if not isinstance(config, dict) or not isinstance(tokenizer, dict) or not vocabulary.strip():
        raise RuntimeError("Whisper 模型元数据不完整；正式模型目录未替换。")

    for filename in files:
        os.replace(stage / filename, target / filename)
    progress("model-ready", "Whisper base 已完成 SHA-256 校验并安装到本机。")
    return {"path": str(target), "bytes": MODEL_BYTES, "sha256": MODEL_SHA256}
