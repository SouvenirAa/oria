"""Explicit official Paddle API OCR; block coordinates are never word boxes."""
from __future__ import annotations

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

from .ocr import _map_box
from .telemetry import event

ENDPOINT = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_OPTIONS = {"useLayoutDetection": True, "useDocOrientationClassify": False,
                    "useDocUnwarping": False, "useChartRecognition": False,
                    "useOcrForImageBlock": True}
_NUMBER_OPTIONS = {"maxNewTokens", "temperature", "repetitionPenalty", "minPixels", "maxPixels"}


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _options(options: dict | None) -> dict:
    if options is not None and not isinstance(options, dict):
        raise ValueError("Paddle options must be an object")
    result = dict(_DEFAULT_OPTIONS)
    for key, value in (options or {}).items():
        if key in _DEFAULT_OPTIONS and type(value) is bool:
            result[key] = value
        elif key == "promptLabel" and isinstance(value, str) and value in {"ocr", "table"}:
            result[key] = value
        elif key in _NUMBER_OPTIONS and type(value) in (int, float) and math.isfinite(value):
            if value < 0 or (key != "temperature" and value == 0):
                raise ValueError("invalid Paddle numeric option")
            result[key] = value
        else:
            raise ValueError("unsupported Paddle option or value")
    # Nonlinear/automatic transforms are intentionally not implemented here.
    if result["useDocUnwarping"] or result["useDocOrientationClassify"]:
        raise ValueError("Paddle automatic transform mapping is not implemented")
    return result


def _configuration() -> tuple[dict, str]:
    environment = {**dotenv_values(_ROOT / ".env"), **os.environ}
    endpoint = environment.get("ORIA_PADDLE_OCR_JOB_URL", ENDPOINT)
    if endpoint != ENDPOINT:
        raise ValueError("only the official Paddle OCR jobs endpoint is allowed")
    config = {"endpoint": endpoint,
              "model": environment.get("ORIA_PADDLE_OCR_MODEL", "PaddleOCR-VL-1.6"),
              "request_timeout_seconds": float(environment.get("ORIA_PADDLE_OCR_REQUEST_TIMEOUT_SECONDS", "120")),
              "poll_timeout_seconds": float(environment.get("ORIA_PADDLE_OCR_POLL_TIMEOUT_SECONDS", "600"))}
    for name in ("request_timeout_seconds", "poll_timeout_seconds"):
        if not math.isfinite(config[name]) or config[name] <= 0:
            raise ValueError("positive finite Paddle timeout required")
    return config, environment.get("ORIA_PADDLE_OCR_TOKEN") or ""


def _result_url(url: str) -> str:
    parsed = urlparse(url)
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or parsed.port not in (None, 443)
            or not re.fullmatch(r"paddleocr-store(?:-\d+)?\.[a-z0-9-]+\.bcebos\.com", parsed.hostname or "")):
        raise ValueError("untrusted Paddle result URL")
    return url


def _write_json(path: Path, value, token: str) -> None:
    path.write_text(_json(value).replace(token, "[REDACTED]") + "\n", encoding="utf-8")


def _response_body(response: httpx.Response):
    try:
        return response.json()
    except ValueError:
        return {"non_json_response": response.text}


def _cached(directory: Path, config_sha: str, result_id: str) -> dict | None:
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest["config_sha256"] != config_sha or not manifest["files"]:
            return None
        for name, expected in manifest["files"].items():
            p = directory / name
            if Path(name).name != name or not p.is_file() or _sha(p) != expected:
                return None
        result = json.loads((directory / "normalized.json").read_text(encoding="utf-8"))
        if result.get("status") == "recognized" and result.get("result_id") == result_id:
            return result
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _parse(raw: str, result: dict, rotation: int) -> None:
    pages = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("errorCode", 0) != 0:
            raise ValueError("Paddle result contains an error")
        pages.extend(item["prunedResult"] for item in record["result"]["layoutParsingResults"])
    if len(pages) != 1:
        raise ValueError("single-image Paddle result must have exactly one page")
    page = pages[0]
    result["returned_page"] = {key: page.get(key) for key in (
        "width", "height", "model_settings", "doc_preprocessor_res")}
    frame_ok = (page.get("width"), page.get("height")) == (
        result["processing_image_width"], result["processing_image_height"])
    preprocessor = page.get("doc_preprocessor_res") or {}
    if preprocessor.get("angle", 0) not in (0, -1, None):
        frame_ok = False
    settings = page.get("model_settings") or {}
    if settings.get("use_doc_preprocessor"):
        # Even equal dimensions cannot prove an unknown nonlinear transform.
        frame_ok = False
    if not frame_ok:
        result["issues"].append("coordinate_mapping_unverified_use_whole_image")
    for index, raw_block in enumerate(page.get("parsing_res_list", [])):
        block = dict(raw_block)
        text = str(block.get("block_content", ""))
        try:
            if not frame_ok:
                raise ValueError("unverified result image frame")
            mapped = _map_box(block["block_bbox"], result["image_width"], result["image_height"], rotation)
            if mapped["coordinate_status"] != "mapped":
                raise ValueError("block outside image frame")
            mapped["coordinate_status"] = "block_only"
        except (ValueError, KeyError, TypeError):
            mapped = {"bbox": [0., 0., float(result["image_width"]), float(result["image_height"])],
                      "bbox_norm": [0., 0., 1., 1.], "coordinate_status": "whole_image_fallback"}
            if "block_box_unverified_use_whole_image" not in result["issues"]:
                result["issues"].append("block_box_unverified_use_whole_image")
        block.update(mapped, block_id=block.get("block_id", index), text=text, text_raw=text,
                     text_corrected=None, confidence=None, words=[], review_status="pending",
                     coordinate_precision="block" if mapped["coordinate_status"] == "block_only" else "whole_image")
        if block.get("block_label") == "table" and "<table" in text.lower():
            block["table_html"] = text
        result["blocks"].append(block)
        if text:
            result["lines"].append({key: block[key] for key in (
                "block_id", "block_label", "text", "text_raw", "text_corrected", "bbox",
                "bbox_norm", "coordinate_status", "coordinate_precision", "confidence", "words", "review_status") if key in block})
    result["text_raw"] = "\n\n".join(block["text_raw"] for block in result["blocks"] if block["text_raw"])
    tokens = re.findall(r"\w+", result["text_raw"])
    frequencies = Counter(tokens)
    if len(tokens) > 500 and frequencies and frequencies.most_common(1)[0][1] >= 100:
        if sum(count for _, count in frequencies.most_common(3)) / len(tokens) > .5:
            result["issues"].append("model_output_repetitive")
            result["quality_blocked"] = True
    result["status"] = "recognized"
    if not result["text_raw"]:
        result["issues"].append("no_text_recognized")
    result["transform"] = {"source_to_processing": f"clockwise_{rotation}_expand",
                           "processing_to_source": "inverse_quarter_turn" if frame_ok else "whole_image_fallback",
                           "automatic_orientation": False, "unwarping": False,
                           "coordinate_precision": "block", "word_coordinates_available": False}


def _exchange(directory: Path, config: dict, token: str, options: dict, observation: dict) -> str:
    started = time.perf_counter()
    with httpx.Client(timeout=config["request_timeout_seconds"], follow_redirects=False,
                      headers={"Authorization": "bearer " + token}) as api:
        with (directory / "input.png").open("rb") as stream:
            response = api.post(config["endpoint"], data={"model": config["model"], "optionalPayload": _json(options)},
                                files={"file": ("input.png", stream, "image/png")})
        observation["submit_http_status"] = response.status_code
        body = _response_body(response)
        _write_json(directory / "submit-response.json", body, token)
        response.raise_for_status()
        job_id = str(body["data"]["jobId"])
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id):
            raise ValueError("invalid Paddle job identity")
        observation["job_id"] = job_id
        observation["timings"]["submit_upload_seconds"] = time.perf_counter() - started
        event("ocr.api_submit_upload", observation["timings"]["submit_upload_seconds"], provider="paddle_api")
        poll_started = time.perf_counter()
        while True:
            remaining = config["poll_timeout_seconds"] - (time.perf_counter() - poll_started)
            if remaining <= 0:
                raise TimeoutError("Paddle polling deadline reached")
            response = api.get(config["endpoint"] + "/" + job_id,
                               timeout=min(config["request_timeout_seconds"], remaining))
            observation["last_status_http_status"] = response.status_code
            status_body = _response_body(response)
            _write_json(directory / "latest-status-response.json", status_body, token)
            response.raise_for_status()
            status = status_body["data"]
            state = status["state"]
            observation["poll_observations"].append({"state": state, "elapsed_seconds": time.perf_counter() - poll_started})
            if state == "done":
                break
            if state not in {"pending", "running"}:
                raise ValueError("Paddle job did not complete successfully")
            time.sleep(min(2., remaining))
        observation["timings"]["queue_processing_poll_seconds"] = time.perf_counter() - poll_started
        event("ocr.api_queue_processing_poll", observation["timings"]["queue_processing_poll_seconds"], provider="paddle_api")
    started = time.perf_counter()
    url = _result_url(status["resultUrl"]["jsonUrl"])
    # A separate client and no redirects prevent forwarding API credentials.
    with httpx.Client(timeout=config["request_timeout_seconds"], follow_redirects=False) as download:
        response = download.get(url)
        response.raise_for_status()
    if token in response.text:
        raise ValueError("credential unexpectedly echoed in OCR output; raw output withheld")
    raw = response.text
    (directory / "result.jsonl").write_text(raw, encoding="utf-8")
    observation["timings"]["result_download_seconds"] = time.perf_counter() - started
    event("ocr.api_result_download", observation["timings"]["result_download_seconds"], provider="paddle_api")
    return raw


def ocr_image(path: Path, language: str = "en", rotation: int = 0, *, scratch_dir: Path,
              cache_dir: Path | None = None, use_cache: bool = True, options: dict | None = None) -> dict:
    """Recognize one image with explicit raw provenance and conservative precision."""
    if type(rotation) is not int or rotation not in (0, 90, 180, 270):
        raise ValueError("rotation must be 0,90,180,270 clockwise")
    path, scratch_dir = Path(path), Path(scratch_dir)
    source_sha = _sha(path)
    config, token = _configuration()
    parameters = _options(options)
    config.update(adapter_version="paddle-official-api-v1", adapter_sha256=_sha(Path(__file__)),
                  requested_language=language, clockwise_pre_rotation=rotation,
                  alpha_background="white", resample="none; exact quarter-turn only",
                  automatic_character_correction=False, optional_payload=parameters)
    config_sha = hashlib.sha256(_json(config).encode()).hexdigest()
    result_id = hashlib.sha256((source_sha + config_sha).encode()).hexdigest()
    result = {"status": "rejected", "engine": "paddleocr.official_api",
              "engine_version": "official-v2-jobs", "engine_model_version": config["model"],
              "engine_identity": {"service": ENDPOINT, "model": config["model"], "weights_sha256": None},
              "requested_language": language, "effective_language": None,
              "source_sha256": source_sha, "config": config, "config_sha256": config_sha,
              "execution_identity_sha256": config_sha, "result_id": result_id,
              "text_raw": "", "text_corrected": None, "corrections": [], "lines": [], "words": [], "blocks": [],
              "confidence": None, "coordinate_space": "image_top_left", "page_unit": "px",
              "review_status": "pending", "facts_approved": False, "eligible_for_import": False,
              "quality_blocked": False, "issues": ["ocr_requires_review", "visual_relations_not_inferred", "word_coordinates_not_provided"]}
    if not token:
        result["issues"].append("paddle_api_token_not_configured")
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
    base = Path(cache_dir) if cache_dir is not None else scratch_dir / "paddle-artifacts"
    base.mkdir(parents=True, exist_ok=True)
    directory = base / result_id
    started = time.perf_counter()
    if use_cache and directory.is_dir():
        cached = _cached(directory, config_sha, result_id)
        if cached is not None:
            event("ocr.cache_lookup", time.perf_counter() - started, provider="paddle_api", cache_hit=True, result_id=result_id)
            return cached
    event("ocr.cache_lookup", time.perf_counter() - started, provider="paddle_api", cache_hit=False, result_id=result_id)
    if directory.exists():
        directory = base / (result_id + ".attempt-" + uuid.uuid4().hex[:12])
    directory.mkdir(exist_ok=False)
    image.save(directory / "input.png", format="PNG")
    result["processing_image_sha256"] = _sha(directory / "input.png")
    _write_json(directory / "request.json", {"config": config, "source_sha256": source_sha,
                "processing_image_sha256": result["processing_image_sha256"], "authorization_recorded": False}, token)
    observation = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "poll_observations": [], "timings": {}, "status": "failed"}
    started = time.perf_counter()
    try:
        raw = _exchange(directory, config, token, parameters, observation)
        parsing = time.perf_counter()
        _parse(raw, result, rotation)
        observation["timings"]["local_result_parse_seconds"] = time.perf_counter() - parsing
        event("ocr.api_result_parse", observation["timings"]["local_result_parse_seconds"], provider="paddle_api")
        observation["status"] = "completed"
    except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, TimeoutError) as error:
        result["issues"].append("paddle_api_execution_or_result_failed")
        result["error_type"] = type(error).__name__
        # Exception text can contain URLs/headers; raw HTTP bodies are separately redacted.
        if isinstance(error, httpx.HTTPStatusError):
            result["http_status"] = error.response.status_code
        event("ocr.provider_failure", 0, provider="paddle_api", status="failed", error_type=type(error).__name__)
    observation.update(finished_at_utc=datetime.now(timezone.utc).isoformat(), seconds=time.perf_counter() - started)
    _write_json(directory / "invocation.json", observation, token)
    event("ocr.api_exchange_total", observation["seconds"], provider="paddle_api", status=observation["status"])
    files = {p.name: _sha(p) for p in directory.iterdir() if p.is_file()}
    result["raw_artifact_ref"] = {"directory": str(directory.resolve()), "files": dict(files)}
    _write_json(directory / "normalized.json", result, token)
    files["normalized.json"] = _sha(directory / "normalized.json")
    _write_json(directory / "manifest.json", {"config_sha256": config_sha, "files": files}, token)
    return result
