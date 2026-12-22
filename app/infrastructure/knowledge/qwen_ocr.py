"""Explicit Qwen official compatible OCR, retaining whole-input precision only."""
from __future__ import annotations

import base64
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
from urllib.parse import urlparse
import uuid

from dotenv import dotenv_values
import httpx
from PIL import Image

from .telemetry import event

BASE_URL = "https://maas.qianwenaiapi.com/compatible-mode/v1"
_ROOT = Path(__file__).resolve().parents[3]
_PROMPTS = {
    "text": "请仅忠实逐字输出图像中的全部可见文字，保持原语言、数字、单位、否定和条件，不翻译、不解释、不补全。图表只抄写可见标签，不推测曲线数值。按阅读顺序保留段落与表格文字，不输出坐标。",
    "table": "请忠实识别图像中的表格，仅输出完整HTML表格，使用table、tr、td、th和实际rowspan、colspan保留合并关系。保留所有表头、数值、单位和脚注的原始文字，不翻译、不计算、不猜测、不补全，不输出坐标。表外脚注可原样放在表格后。",
}


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, value, token: str) -> None:
    text = _json(value)
    if token:
        text = text.replace(token, "[REDACTED]")
    path.write_text(text + "\n", encoding="utf-8")


def _configuration() -> tuple[dict, str]:
    environment = {**dotenv_values(_ROOT / ".env"), **os.environ}
    url = environment.get("ORIA_QWEN_OCR_BASE_URL", BASE_URL).rstrip("/")
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.hostname not in {
            "maas.qianwenaiapi.com", "cn-beijing.maas.qianwenaiapi.com"}
            or parsed.port not in (None, 443) or parsed.username or parsed.password
            or parsed.path != "/compatible-mode/v1" or parsed.query or parsed.fragment):
        raise ValueError("only the configured official Qwen compatible endpoint is allowed")
    timeout = float(environment.get("ORIA_QWEN_OCR_REQUEST_TIMEOUT_SECONDS", "120"))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("positive finite Qwen timeout required")
    model = environment.get("ORIA_QWEN_OCR_MODEL", "qwen-vl-ocr")
    if model not in {"qwen-vl-ocr", "qwen-vl-ocr-2025-11-20"}:
        raise ValueError("unsupported Qwen OCR model")
    return {"endpoint": url + "/chat/completions", "model": model,
            "request_timeout_seconds": timeout}, environment.get("ORIA_QWEN_OCR_API_KEY") or ""


def _options(options: dict | None) -> dict:
    if options is not None and (not isinstance(options, dict) or set(options) - {"task"}):
        raise ValueError("unsupported Qwen OCR options")
    task = (options or {}).get("task", "text")
    if task not in _PROMPTS:
        raise ValueError("unsupported Qwen OCR task")
    return {"task": task, "prompt": _PROMPTS[task], "max_tokens": 8192, "temperature": 0}


def _cached(directory: Path, config_sha: str, result_id: str) -> dict | None:
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest["config_sha256"] != config_sha or not manifest["files"]:
            return None
        for name, expected in manifest["files"].items():
            if Path(name).name != name or _sha(directory / name) != expected:
                return None
        result = json.loads((directory / "normalized.json").read_text(encoding="utf-8"))
        if result.get("status") == "recognized" and result.get("result_id") == result_id:
            return result
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _parse(body: dict, result: dict, task: str) -> None:
    choice = body["choices"][0]
    text = choice["message"]["content"]
    if not isinstance(text, str):
        raise ValueError("Qwen OCR content is not text")
    result.update(text_raw=text, returned_model=body.get("model"),
                  finish_reason=choice.get("finish_reason"), usage=body.get("usage"),
                  usage_available=isinstance(body.get("usage"), dict))
    if choice.get("finish_reason") == "length":
        result["quality_blocked"] = True
        result["issues"].append("model_output_truncated")
    tokens = re.findall(r"\w+", text)
    counts = Counter(tokens)
    if len(tokens) > 500 and counts and counts.most_common(1)[0][1] >= 100:
        if sum(v for _, v in counts.most_common(3)) / len(tokens) > .5:
            result["quality_blocked"] = True
            result["issues"].append("model_output_repetitive")
    html_tables = re.findall(r"<table\b[^>]*>.*?</table\s*>", text, re.I | re.S) if task == "table" else []
    # These are output blocks, never detected local regions. Full-input geometry
    # is deliberately shared even when more than one HTML table was returned.
    contents = [("table", markup) for markup in html_tables] if html_tables else [("text", text)]
    if task == "table" and not html_tables:
        result["issues"].append("table_html_not_returned")
    for index, (label, content) in enumerate(contents):
        block = {"block_id": index, "block_label": label, "text": content, "text_raw": content,
                 "block_content": content, "text_corrected": None, "confidence": None,
                 "bbox": [0., 0., float(result["image_width"]), float(result["image_height"])],
                 "bbox_norm": [0., 0., 1., 1.], "coordinate_status": "whole_image_fallback",
                 "coordinate_precision": "whole_image", "words": [], "review_status": "pending"}
        if label == "table":
            block["table_html"] = content
        result["blocks"].append(block)
        if content:
            result["lines"].append(dict(block))
    result["status"] = "recognized"
    if not text.strip():
        result["issues"].append("no_text_recognized")


def ocr_image(path: Path, language: str = "en", rotation: int = 0, *, scratch_dir: Path,
              cache_dir: Path | None = None, use_cache: bool = True, options: dict | None = None) -> dict:
    """One non-streaming request; no engine fallback, automatic retry or invented boxes."""
    if type(rotation) is not int or rotation not in (0, 90, 180, 270):
        raise ValueError("rotation must be 0,90,180,270 clockwise")
    path = Path(path)
    source_sha = _sha(path)
    config, token = _configuration()
    parameters = _options(options)
    config.update(adapter_version="qwen-compatible-ocr-v1", adapter_sha256=_sha(Path(__file__)),
                  requested_language=language, clockwise_pre_rotation=rotation,
                  alpha_background="white", resample="none; exact quarter-turn only",
                  automatic_character_correction=False, parameters=parameters)
    config_sha = hashlib.sha256(_json(config).encode()).hexdigest()
    result_id = hashlib.sha256((source_sha + config_sha).encode()).hexdigest()
    result = {"status": "rejected", "engine": "qwen.official_api",
              "engine_version": "compatible-chat-completions", "engine_model_version": config["model"],
              "engine_identity": {"service": config["endpoint"], "model": config["model"], "weights_sha256": None},
              "requested_language": language, "effective_language": None, "source_sha256": source_sha,
              "config": config, "config_sha256": config_sha, "execution_identity_sha256": config_sha,
              "result_id": result_id, "text_raw": "", "text_corrected": None, "corrections": [],
              "lines": [], "words": [], "blocks": [], "confidence": None,
              "coordinate_space": "image_top_left", "page_unit": "px", "review_status": "pending",
              "facts_approved": False, "eligible_for_import": False, "quality_blocked": False,
              "usage": None, "usage_available": False,
              "issues": ["ocr_requires_review", "visual_relations_not_inferred", "word_coordinates_not_provided",
                         "whole_input_location_only"],
              "transform": {"source_to_processing": f"clockwise_{rotation}_expand",
                            "processing_to_source": "whole_image_fallback", "automatic_orientation": False,
                            "unwarping": False, "coordinate_precision": "whole_image",
                            "word_coordinates_available": False}}
    if not token:
        result["issues"].append("qwen_api_key_not_configured")
        return result
    try:
        with Image.open(path) as opened:
            opened.load()
            result["image_width"], result["image_height"] = opened.size
            if min(opened.size) < 32 or opened.getexif().get(274, 1) != 1:
                result["issues"].append("invalid_image_size_or_unmapped_exif_orientation")
                return result
            rgba = opened.convert("RGBA")
            image = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        result["issues"].append("invalid_or_unsupported_image")
        return result
    if rotation:
        image = image.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                                 270: Image.Transpose.ROTATE_90}[rotation])
    result["processing_image_width"], result["processing_image_height"] = image.size
    base = Path(cache_dir) if cache_dir is not None else Path(scratch_dir) / "qwen-artifacts"
    base.mkdir(parents=True, exist_ok=True)
    directory = base / result_id
    if use_cache and directory.is_dir():
        cached = _cached(directory, config_sha, result_id)
        if cached is not None:
            event("ocr.cache_hit", 0, provider="qwen_api", cache_hit=True, result_id=result_id)
            return cached
    if directory.exists():
        directory = base / (result_id + ".attempt-" + uuid.uuid4().hex[:12])
    directory.mkdir(exist_ok=False)
    image.save(directory / "input.png", format="PNG")
    result["processing_image_sha256"] = _sha(directory / "input.png")
    _write(directory / "request.json", {"config": config, "source_sha256": source_sha,
           "processing_image_sha256": result["processing_image_sha256"],
           "authorization_recorded": False, "image_encoding": "base64 PNG; bytes retained in input.png"}, token)
    observation = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "status": "failed",
                   "usage": None, "usage_available": False, "attempt_count": 1}
    started = time.perf_counter()
    try:
        payload = {"model": config["model"], "stream": False, "temperature": parameters["temperature"],
                   "max_tokens": parameters["max_tokens"], "messages": [{"role": "user", "content": [
                       {"type": "image_url", "image_url": {"url": "data:image/png;base64," +
                           base64.b64encode((directory / "input.png").read_bytes()).decode("ascii")}},
                       {"type": "text", "text": parameters["prompt"]}]}]}
        with httpx.Client(timeout=config["request_timeout_seconds"], follow_redirects=False) as client:
            response = client.post(config["endpoint"], json=payload,
                                   headers={"Authorization": "Bearer " + token})
        observation["http_status"] = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = {"non_json_response": response.text}
        _write(directory / "response.json", body, token)
        observation.update(usage=body.get("usage"), usage_available=isinstance(body.get("usage"), dict),
                           returned_model=body.get("model"), request_id=response.headers.get("x-request-id"))
        result.update(usage=observation["usage"], usage_available=observation["usage_available"])
        response.raise_for_status()
        if token in _json(body):
            raise ValueError("credential echoed in OCR output")
        _parse(body, result, parameters["task"])
        observation.update(status="completed", finish_reason=result["finish_reason"])
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, IndexError) as error:
        result["issues"].append("qwen_api_execution_or_result_failed")
        result["error_type"] = type(error).__name__
        if isinstance(error, httpx.HTTPStatusError):
            result["http_status"] = error.response.status_code
        event("ocr.provider_failure", 0, provider="qwen_api", status="failed", error_type=type(error).__name__)
    observation.update(finished_at_utc=datetime.now(timezone.utc).isoformat(), seconds=time.perf_counter() - started)
    _write(directory / "invocation.json", observation, token)
    event("ocr.api_exchange_total", observation["seconds"], provider="qwen_api", status=observation["status"])
    files = {p.name: _sha(p) for p in directory.iterdir() if p.is_file()}
    result["raw_artifact_ref"] = {"directory": str(directory.resolve()), "files": dict(files)}
    _write(directory / "normalized.json", result, token)
    files["normalized.json"] = _sha(directory / "normalized.json")
    _write(directory / "manifest.json", {"config_sha256": config_sha, "files": files}, token)
    return result
