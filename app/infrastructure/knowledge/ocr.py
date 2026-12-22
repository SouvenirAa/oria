"""Offline OCR candidates with coordinates referring to the unmodified input image.

The Windows bridge uses installed WinRT languages only. OCR never approves facts,
table relationships, diagram connections, or model/negation corrections.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

from PIL import Image

_BRIDGE = Path(__file__).resolve().parents[3] / "scripts" / "knowledge_ocr_windows.ps1"
_CRITICAL = "0123456789<>≥≤不未"


def _run_bridge(image: Path | None = None, language: str = "en") -> dict:
    executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    if os.name != "nt" or not executable.is_file():
        return {"status": "unavailable", "error": "Windows PowerShell5.1 unavailable"}
    source = _BRIDGE.read_text(encoding="utf-8")
    # Inline commands are supported by this host; no ExecutionPolicy/settings change.
    invocation = "& {\n" + source + "\n} "
    invocation += "-Probe" if image is None else (
        "-ImagePath $env:ORIA_OCR_IMAGE -Language $env:ORIA_OCR_LANGUAGE"
    )
    invocation += "\n\n"
    environment = dict(os.environ, ORIA_OCR_IMAGE=str(image or ""),
                       ORIA_OCR_LANGUAGE=language)
    try:
        process = subprocess.run(
            [str(executable), "-NoProfile", "-NonInteractive", "-Command", "-"],
            input=invocation, text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=40, env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"status": "unavailable", "error": str(error)}
    try:
        result = json.loads(process.stdout.strip())
    except json.JSONDecodeError:
        return {"status": "engine_error", "error": process.stderr.strip(),
                "stdout": process.stdout}
    result["bridge_returncode"] = process.returncode
    if process.stderr.strip():
        result["bridge_stderr"] = process.stderr.strip()
    return result


def probe_ocr() -> dict:
    """Inspect available installed engines/languages without changing the host."""
    return _run_bridge()


def _map_box(bbox, width: int, height: int, rotation: int, angle: float = 0) -> dict:
    """Map WinRT text-aligned box through TextAngle then inverse quarter-turn.

    Image coordinates are continuous edges with top-left origin. Positive angles
    are clockwise in the y-down image frame. See Microsoft's OCR overlay sample.
    """
    x0, y0, x1, y1 = map(float, bbox)
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1, angle)):
        raise ValueError("Non-finite OCR coordinates")
    if x0 >= x1 or y0 >= y1:
        raise ValueError("Empty OCR word box")
    pw, ph = (height, width) if rotation in (90, 270) else (width, height)
    radians = math.radians(angle)
    cosine, sine = math.cos(radians), math.sin(radians)
    polygon = []
    for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        dx, dy = x - pw / 2, y - ph / 2
        x, y = pw / 2 + cosine * dx - sine * dy, ph / 2 + sine * dx + cosine * dy
        if rotation == 90:
            x, y = y, height - x
        elif rotation == 180:
            x, y = width - x, height - y
        elif rotation == 270:
            x, y = width - y, x
        polygon.append([x, y])
    raw_bounds = [min(p[0] for p in polygon), min(p[1] for p in polygon),
                  max(p[0] for p in polygon), max(p[1] for p in polygon)]
    bounds = [max(0.0, min(float(limit), value))
              for value, limit in zip(raw_bounds, (width, height, width, height))]
    if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
        raise ValueError("OCR word is outside the input image")
    return {
        "bbox": bounds,
        "bbox_norm": [v / limit for v, limit in zip(bounds, (width, height, width, height))],
        "source_polygon": polygon,
        "coordinate_space": "image_top_left",
        "coordinate_status": "clipped_at_image_bounds" if raw_bounds != bounds else "mapped",
    }


def ocr_image(
    path: Path, language: str = "en", rotation: int = 0, *, scratch_dir: Path | None = None
) -> dict:
    """Return pending OCR candidates; rotation is clockwise pre-correction.

    The returned bbox/bbox_norm always refer to the original input image, not the
    rotated temporary PNG. A caller rendering/cropping a PDF must additionally
    compose its explicit crop/render transform; this function does not invent it.
    """
    if type(rotation) is not int or rotation not in (0, 90, 180, 270):
        raise ValueError("rotation must be 0,90,180,270 clockwise")
    path = Path(path)
    original_bytes = path.read_bytes()
    source_sha = hashlib.sha256(original_bytes).hexdigest()
    config = {
        "adapter_version": "windows-ocr-v1",
        "adapter_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "bridge_sha256": hashlib.sha256(_BRIDGE.read_bytes()).hexdigest(),
        "requested_language": language,
        "clockwise_pre_rotation": rotation,
        "alpha_background": "white",
        "min_image_side_px": 32,
        "resample": "none; exact quarter-turn only",
        "automatic_character_correction": False,
    }
    config_sha = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    result = {
        "status": "rejected", "engine": "windows.media.ocr", "engine_version": None,
        "engine_model_version": None, "requested_language": language,
        "effective_language": None, "source_sha256": source_sha,
        "config": config, "config_sha256": config_sha,
        "result_id": hashlib.sha256((source_sha + config_sha).encode()).hexdigest(),
        "text_raw": "", "text_corrected": None, "corrections": [],
        "lines": [], "words": [], "confidence": None,
        "coordinate_space": "image_top_left", "page_unit": "px",
        "review_status": "pending", "facts_approved": False, "eligible_for_import": False,
        "issues": [],
    }
    try:
        with Image.open(io.BytesIO(original_bytes)) as opened:
            opened.load()
            width, height = opened.size
            result.update(image_width=width, image_height=height)
            if min(width, height) < config["min_image_side_px"]:
                result["issues"] = ["image_too_small_for_reliable_ocr"]
                return result
            if opened.getexif().get(274, 1) != 1:
                result["issues"] = ["exif_orientation_requires_explicit_source_transform"]
                return result
            rgba = opened.convert("RGBA")
            image = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        result["issues"] = ["invalid_or_unsupported_image"]
        result["error"] = str(error)
        return result
    operations = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                  270: Image.Transpose.ROTATE_90}
    if rotation:
        image = image.transpose(operations[rotation])
    result["processing_image_width"], result["processing_image_height"] = image.size
    try:
        with tempfile.TemporaryDirectory(prefix="oria-ocr-", dir=scratch_dir) as temporary:
            processed = Path(temporary) / "input.png"
            image.save(processed, format="PNG")
            result["processing_image_sha256"] = hashlib.sha256(processed.read_bytes()).hexdigest()
            raw = _run_bridge(processed, language)
    except OSError as error:
        result["issues"] = ["preprocessing_io_error"]
        result["error"] = str(error)
        return result
    result["raw_engine_result"] = raw
    identity = raw.get("identity", {})
    result["engine_identity"] = identity
    result["engine_version"] = identity.get("engine_version")
    result["effective_language"] = raw.get("effective_language")
    execution = {"config_sha256": config_sha, "engine_identity": identity,
                 "effective_language": result["effective_language"]}
    result["execution_identity_sha256"] = hashlib.sha256(
        json.dumps(execution, sort_keys=True).encode()
    ).hexdigest()
    result["result_id"] = hashlib.sha256(
        (source_sha + result["execution_identity_sha256"]).encode()
    ).hexdigest()
    if raw.get("status") != "recognized":
        result["issues"] = [raw.get("status", "engine_error")]
        return result
    angle = raw.get("text_angle_degrees")
    result["engine_text_angle_degrees"] = angle
    result["transform"] = {
        "source_to_processing": f"clockwise_{rotation}_expand",
        "engine_box_to_processing": "clockwise_TextAngle_around_processing_center",
        "processing_to_source": "inverse_quarter_turn",
        "crop": None, "render_dpi": None,
    }
    try:
        for line_index, line in enumerate(raw.get("lines", [])):
            words = []
            for word_index, word in enumerate(line.get("words", [])):
                mapped = _map_box(word["bbox"], width, height, rotation, float(angle or 0))
                text = word["text"]
                item = {
                    **mapped, "text": text, "text_raw": text, "text_corrected": None,
                    "confidence": None, "line_index": line_index, "word_index": word_index,
                    "engine_bbox": word["bbox"], "review_status": "pending",
                    "key_character_review_required": any(c in text for c in _CRITICAL)
                    or text.lower() in {"not", "no", "never", "bios", "ti", "super"},
                }
                words.append(item)
                result["words"].append(item)
            if words:
                box = [min(w["bbox"][0] for w in words), min(w["bbox"][1] for w in words),
                       max(w["bbox"][2] for w in words), max(w["bbox"][3] for w in words)]
                result["lines"].append({
                    "text": line["text"], "text_raw": line["text"], "text_corrected": None,
                    "bbox": box,
                    "bbox_norm": [v / s for v, s in zip(box, (width, height, width, height))],
                    "words": words, "confidence": None, "review_status": "pending",
                })
    except (KeyError, TypeError, ValueError) as error:
        result["issues"] = ["coordinate_mapping_failed_use_whole_image"]
        result["error"] = str(error)
        result["lines"], result["words"] = [], []
        return result
    result["text_raw"] = raw.get("text", "")
    result["status"] = "recognized" if result["words"] else "rejected"
    result["issues"] = ["ocr_requires_review", "visual_relations_not_inferred"]
    if not result["words"]:
        result["issues"].append("no_text_recognized")
    return result

