"""Offline ABBYY desktop CLI adapter; no desktop input or implicit OCR fallback.

The PDF text layer is an OCR observation, not an approved transcription. Precise
boxes are exposed only when the exported page visually agrees with the input.
Raw PDF/report and invocation timings remain separate from normalized evidence.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from functools import lru_cache
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET

from PIL import Image, ImageChops, ImageFilter, ImageStat

from .ocr import _CRITICAL, _map_box
from .telemetry import event

_DEFAULT_EXE = Path(r"D:\UtilityTools\PDFTools\ABBYY FR16\ABBYY FineReader 16\FineReaderOCR.exe")
_LANGUAGES = {"en": "English", "en-US": "English", "zh-Hans": "ChinesePRC English",
              "zh-CN": "ChinesePRC English", "zh-Hant": "ChineseTaiwan English",
              "zh-TW": "ChineseTaiwan English", "ja": "Japanese English",
              "ja-JP": "Japanese English"}
_LOCK = Path(__file__).resolve().parents[3] / "data/knowledge/.abbyy-cli.lock"


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=8)
def _file_identity(path: str, size: int, modified_ns: int) -> dict:
    """Only public binary identity; never read licensing/activation files."""
    version = None
    if os.name == "nt":
        dll = ctypes.windll.version
        length = dll.GetFileVersionInfoSizeW(path, None)
        if length:
            data = ctypes.create_string_buffer(length)
            if dll.GetFileVersionInfoW(path, 0, length, data):
                pointer, length = ctypes.c_void_p(), ctypes.c_uint()
                if dll.VerQueryValueW(data, "\\", ctypes.byref(pointer), ctypes.byref(length)):
                    values = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32))
                    version = ".".join(str(v) for v in (
                        values[2] >> 16, values[2] & 65535,
                        values[3] >> 16, values[3] & 65535))
    return {"filename": Path(path).name, "bytes": size, "sha256": _sha(Path(path)),
            "file_version": version}


def _engine_identity(executable: Path) -> dict:
    binaries = []
    for path in (executable, executable.with_name("OcrEngine.Background.Host.exe")):
        if path.is_file():
            stat = path.stat()
            binaries.append(_file_identity(str(path), stat.st_size, stat.st_mtime_ns))
    return {"binaries": binaries, "license_edition": "unverified",
            "license_limits": "unverified"}


def _settings_identity() -> dict:
    # This is the application's OCR/export settings subtree, not license data.
    path = Path(os.environ.get("APPDATA", "")) / "ABBYY/FineReader/16/fineUI.CommonSettings.xml"
    if not path.is_file():
        return {"status": "unavailable", "cache_reuse_allowed": False}
    try:
        root = ET.parse(path).getroot()
        batch = next(e for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "batchOptions")
        def normalized(element):
            return {"tag": element.tag, "attributes": dict(sorted(element.attrib.items())),
                    "text": (element.text or "").strip(),
                    "children": [normalized(child) for child in element]}
        return {"status": "captured", "source": "fineUI.CommonSettings.xml/batchOptions",
                "sha256": hashlib.sha256(_json(normalized(batch)).encode()).hexdigest(),
                "cache_reuse_allowed": True}
    except (OSError, ET.ParseError, StopIteration):
        return {"status": "unreadable", "cache_reuse_allowed": False}


@contextmanager
def _serial_cli(timeout: float):
    """One shared file lock across local pipeline processes; no app termination."""
    import msvcrt
    _LOCK.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    with _LOCK.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        while True:
            try:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.perf_counter() - started >= timeout:
                    raise TimeoutError("ABBYY CLI serial lock wait exceeded")
                time.sleep(.1)
        event("ocr.serial_lock_wait", time.perf_counter() - started, provider="abbyy")
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _launch(executable: Path, source: Path, language: str, directory: Path, timeout: float) -> dict:
    args = [str(executable), str(source), "/lang", *language.split(), "/out",
            str(directory / "result.pdf"), "/report", str(directory / "report.xml")]
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    observation = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "args": args,
                   "desktop_input_used": False, "launch_window_style": "hidden"}
    started = time.perf_counter()
    with (directory / "stdout.bin").open("wb") as stdout, (directory / "stderr.bin").open("wb") as stderr:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                   startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW,
                                   shell=False)
        observation["owned_pid"] = process.pid
        try:
            observation.update(status="exited", returncode=process.wait(timeout=timeout))
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
                observation["owned_process_cleanup"] = "terminated"
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
                observation["owned_process_cleanup"] = "killed"
            observation.update(status="timed_out", returncode=None)
    observation["seconds"] = time.perf_counter() - started
    event("ocr.abbyy_cli", observation["seconds"], provider="abbyy",
          status="completed" if observation.get("returncode") == 0 else "failed")
    report = directory / "report.xml"
    if report.is_file():
        try:
            operations = []
            for operation in ET.parse(report).getroot().findall("taOperation"):
                name = operation.attrib.get("class", "unknown").split(".")[-1]
                seconds = float(operation.attrib["duration"])
                operations.append({"operation": name, "seconds": seconds})
                event("ocr.abbyy_report." + name, seconds, provider="abbyy",
                      interpretation="application-reported operation, not pure model inference")
            observation["application_report_operations"] = operations
        except (ET.ParseError, KeyError, ValueError) as error:
            observation["report_parse_error"] = str(error)
    (directory / "invocation.json").write_text(_json(observation) + "\n", encoding="utf-8")
    return observation


def _alignment(source: Image.Image, rendered: Image.Image) -> dict:
    """Measured visual guard against crop, deskew, orientation and reflow changes.

    A one-pixel tolerance at max-side 1600 permits MRC/downsampling artifacts.
    This validates image-frame alignment, not the OCR characters themselves.
    """
    ratio_error = abs(source.width / source.height - rendered.width / rendered.height) / (source.width / source.height)
    scale = min(1., 1600 / max(source.size))
    size = (max(1, round(source.width * scale)), max(1, round(source.height * scale)))
    a = source.convert("L").resize(size)
    b = rendered.convert("L").resize(size)
    mae = ImageStat.Stat(ImageChops.difference(a, b)).mean[0] / 255
    ink_a = a.point(lambda v: 255 if v < 190 else 0)
    ink_b = b.point(lambda v: 255 if v < 190 else 0)
    dilated_a, dilated_b = ink_a.filter(ImageFilter.MaxFilter(3)), ink_b.filter(ImageFilter.MaxFilter(3))
    count_a, count_b = ink_a.histogram()[255], ink_b.histogram()[255]
    covered_a = ImageChops.multiply(ink_a, dilated_b).histogram()[255]
    covered_b = ImageChops.multiply(ink_b, dilated_a).histogram()[255]
    recall, precision = covered_a / max(1, count_a), covered_b / max(1, count_b)
    passed = ratio_error <= .002 and mae <= .08 and min(precision, recall) >= .92 and min(count_a, count_b) >= 20
    return {"status": "verified" if passed else "unverified", "method": "render_pixel_frame_and_bidirectional_ink_coverage_v1",
            "aspect_relative_error": ratio_error, "grayscale_mean_absolute_error": mae,
            "ink_precision": precision, "ink_recall": recall, "comparison_size": list(size),
            "tolerance_px_at_comparison_size": 1,
            "limits": {"aspect_relative_error": .002, "grayscale_mae": .08, "min_ink_coverage": .92},
            "character_accuracy_verified": False}


def _coarse_line(result: dict) -> None:
    if result["text_raw"]:
        result["lines"] = [{"text": result["text_raw"], "text_raw": result["text_raw"],
                            "text_corrected": None, "bbox": [0., 0., float(result["image_width"]), float(result["image_height"])],
                            "bbox_norm": [0., 0., 1., 1.], "words": [], "confidence": None,
                            "coordinate_status": "whole_image_fallback", "review_status": "pending"}]


def _read_pdf_content(pdf: Path, image: Image.Image, result: dict, rotation: int) -> None:
    import pdfplumber
    import pypdfium2 as pdfium
    with pdfplumber.open(pdf) as document:
        if len(document.pages) != 1:
            result["issues"].append("unexpected_export_page_count")
            result["text_raw"] = "\n".join(page.extract_text(layout=False) or "" for page in document.pages)
            _coarse_line(result)
            return
        page = document.pages[0]
        result["text_raw"] = page.extract_text(layout=False) or ""
        with pdfium.PdfDocument(pdf) as rendered_document:
            rendered_page = rendered_document[0]
            scale = min(image.width / rendered_page.get_width(), 1600 / max(rendered_page.get_size()))
            bitmap = rendered_page.render(scale=scale)
            rendered = bitmap.to_pil().copy()
            bitmap.close()
            rendered_page.close()
        alignment = _alignment(image, rendered)
        result["alignment_verification"] = alignment
        if alignment["status"] != "verified":
            result["issues"].append("coordinate_mapping_unverified_use_whole_image")
            _coarse_line(result)
            return
        raw_words = page.extract_words(x_tolerance=2, y_tolerance=2, keep_blank_chars=False, return_chars=True)
        if any(not word.get("upright", True) for word in raw_words):
            result["issues"].append("non_upright_export_word_use_whole_image")
            _coarse_line(result)
            return
        line_groups = []
        for raw in raw_words:
            if not line_groups or abs(raw["top"] - line_groups[-1][0]["top"]) > max(2., (raw["bottom"] - raw["top"]) * .5):
                line_groups.append([])
            line_groups[-1].append(raw)
        for line_index, group in enumerate(line_groups):
            words = []
            for word_index, raw in enumerate(group):
                box = [raw["x0"] / page.width * image.width,
                       raw["top"] / page.height * image.height,
                       raw["x1"] / page.width * image.width,
                       raw["bottom"] / page.height * image.height]
                mapped = _map_box(box, result["image_width"], result["image_height"], rotation)
                text = raw["text"]
                word = {**mapped, "text": text, "text_raw": text, "text_corrected": None,
                        "engine_bbox": [raw["x0"], raw["top"], raw["x1"], raw["bottom"]],
                        "engine_coordinate_space": "derived_pdf_top_left", "confidence": None,
                        "source_mcids": sorted({c["mcid"] for c in raw.get("chars", []) if type(c.get("mcid")) is int}),
                        "source_mcids_complete": bool(raw.get("chars")) and all(type(c.get("mcid")) is int for c in raw.get("chars", [])),
                        "line_index": line_index, "word_index": word_index, "review_status": "pending",
                        "key_character_review_required": any(c in text for c in _CRITICAL)
                        or text.lower() in {"not", "no", "never", "bios", "ti", "super"}}
                words.append(word)
                result["words"].append(word)
            if words:
                bbox = [min(w["bbox"][0] for w in words), min(w["bbox"][1] for w in words),
                        max(w["bbox"][2] for w in words), max(w["bbox"][3] for w in words)]
                text = " ".join(w["text"] for w in words)
                result["lines"].append({"text": text, "text_raw": text, "text_corrected": None,
                                        "bbox": bbox, "bbox_norm": [v / s for v, s in zip(bbox, (result["image_width"], result["image_height"], result["image_width"], result["image_height"]))],
                                        "words": words, "confidence": None, "review_status": "pending"})
        result["transform"] = {"source_to_processing": f"clockwise_{rotation}_expand",
                               "export_pdf_to_processing": "normalized_verified_image_frame",
                               "processing_to_source": "inverse_quarter_turn",
                               "derived_pdf_size_pt": [page.width, page.height]}
        from .abbyy_tables import enrich_native_tables
        result.update(enrich_native_tables({**result, "status": "recognized"}, pdf))
        _tag_native_table_membership(result)


def _tag_native_table_membership(result: dict) -> None:
    """Suppressible membership comes from actual MCIDs, never text positions."""
    memberships = {table["native_table_index"]: set(table["mcids"])
                   for table in result.get("native_tables", [])}
    for word in result.get("words", []):
        ids = set(word.get("source_mcids", []))
        word["native_table_indices"] = [index for index, mcids in memberships.items()
                                        if ids and word.get("source_mcids_complete") and ids <= mcids]
    for line in result.get("lines", []):
        words = line.get("words", [])
        common = set(words[0].get("native_table_indices", [])) if words else set()
        for word in words[1:]:
            common.intersection_update(word.get("native_table_indices", []))
        line["native_table_indices"] = sorted(common)


def reparse_observation(ocr_result: dict) -> dict:
    """Reparse verified historical export without OCR, cache writes or identity edits."""
    from .abbyy_tables import VERSION, enrich_native_tables
    result = deepcopy(ocr_result)
    if result.get("engine") != "abbyy.finereader.desktop_cli" or result.get("status") != "recognized":
        result.update(native_tables=[], native_table_status="not_applicable",
                      native_table_diagnostics=[{"reason": "historical_ocr_not_recognized"}])
        return result
    ref = result.get("raw_artifact_ref", {})
    try:
        directory = Path(ref["directory"])
        for name, expected in ref["files"].items():
            if Path(name).name != name or _sha(directory / name) != expected:
                raise ValueError("historical_raw_artifact_hash_mismatch")
        if not {"input.png", "result.pdf"} <= ref["files"].keys():
            raise ValueError("historical_pdf_or_input_missing")
        prior_hash = hashlib.sha256(_json(ocr_result).encode()).hexdigest()
        with Image.open(directory / "input.png") as source:
            image = source.convert("RGB")
        if result.get("processing_image_sha256") != _sha(directory / "input.png"):
            raise ValueError("historical_processing_image_hash_mismatch")
        result.update(lines=[], words=[], text_raw="", native_tables=[],
                      native_table_status="pending_no_table",
                      native_table_diagnostics=[{"reason": "native_structure_not_parsed_with_coarse_text"}])
        _read_pdf(directory / "result.pdf", image, result, result["config"].get("clockwise_pre_rotation", 0))
        result["parse_identity"] = {"version": "abbyy-archived-export-reparse:k1.1",
                                    "adapter_sha256": _sha(Path(__file__)),
                                    "native_table_parser_version": VERSION,
                                    "native_table_parser": deepcopy(result.get("native_table_parser")),
                                    "prior_observation_sha256": prior_hash, "new_ocr_performed": False}
        result["issues"] = sorted(set(result.get("issues", [])))
        return result
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Keep independently valid historical text while isolating missing structure.
        result = deepcopy(ocr_result)
        result.update(native_tables=[], native_table_status="pending_no_table",
                      native_table_diagnostics=[{"reason": str(error)}])
        return result


def _read_pdf(pdf: Path, image: Image.Image, result: dict, rotation: int) -> None:
    started = time.perf_counter()
    status = "completed"
    try:
        _read_pdf_content(pdf, image, result, rotation)
    except BaseException:
        status = "failed"
        raise
    finally:
        event("ocr.export_parse_and_alignment", time.perf_counter() - started,
              provider="abbyy", status=status)


def _cached(directory: Path, config_sha: str) -> dict | None:
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest["config_sha256"] != config_sha:
            return None
        for name, expected in manifest["files"].items():
            path = directory / name
            if Path(name).name != name or not path.is_file() or _sha(path) != expected:
                return None
        result = json.loads((directory / "normalized.json").read_text(encoding="utf-8"))
        return result if result.get("status") == "recognized" else None
    except (OSError, KeyError, ValueError):
        return None


def ocr_image(path: Path, language: str = "en", rotation: int = 0, *,
              scratch_dir: Path, cache_dir: Path | None = None, use_cache: bool = True) -> dict:
    """Recognize one image, preserving raw output and separate measured operations.

    Cache hits require unchanged binary, OCR settings, image, adapter and raw files.
    Invalid cache is retained as evidence and a fresh uniquely named attempt runs.
    """
    if type(rotation) is not int or rotation not in (0, 90, 180, 270):
        raise ValueError("rotation must be 0,90,180,270 clockwise")
    path, scratch_dir = Path(path), Path(scratch_dir)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    source = path.read_bytes()
    source_sha = hashlib.sha256(source).hexdigest()
    executable = Path(os.environ.get("ORIA_ABBYY_EXE", str(_DEFAULT_EXE)))
    settings = _settings_identity()
    identity = _engine_identity(executable)
    from . import abbyy_tables
    config = {"adapter_version": "abbyy-desktop-cli-v1", "adapter_sha256": _sha(Path(__file__)),
              "native_table_parser": {"version": abbyy_tables.VERSION,
                                      "code_sha256": _sha(Path(abbyy_tables.__file__))},
              "requested_language": language, "cli_language": _LANGUAGES.get(language),
              "clockwise_pre_rotation": rotation, "alpha_background": "white",
              "min_image_side_px": 32, "resample": "none; exact quarter-turn only",
              "automatic_character_correction": False, "output": "searchable_pdf",
              "engine_identity": identity, "application_settings": settings,
              "coordinate_guard": "render_pixel_frame_and_bidirectional_ink_coverage_v1"}
    config_sha = hashlib.sha256(_json(config).encode()).hexdigest()
    result_id = hashlib.sha256((source_sha + config_sha).encode()).hexdigest()
    result = {"status": "rejected", "engine": "abbyy.finereader.desktop_cli",
              "engine_version": identity["binaries"][0]["file_version"] if identity["binaries"] else None,
              "engine_model_version": None, "engine_identity": identity,
              "requested_language": language, "effective_language": _LANGUAGES.get(language),
              "source_sha256": source_sha, "config": config, "config_sha256": config_sha,
              "execution_identity_sha256": config_sha, "result_id": result_id,
              "text_raw": "", "text_corrected": None, "corrections": [], "lines": [], "words": [],
              "confidence": None, "coordinate_space": "image_top_left", "page_unit": "px",
              "review_status": "pending", "facts_approved": False, "eligible_for_import": False,
              "issues": ["ocr_requires_review", "visual_relations_not_inferred"]}
    if language not in _LANGUAGES:
        result["issues"] = ["unsupported_language"]
        result["effective_language"] = None
        return result
    if os.name != "nt" or not executable.is_file():
        result["issues"] = ["abbyy_cli_unavailable"]
        return result
    try:
        with Image.open(io.BytesIO(source)) as opened:
            opened.load()
            result["image_width"], result["image_height"] = opened.size
            if min(opened.size) < 32:
                result["issues"] = ["image_too_small_for_reliable_ocr"]
                return result
            if opened.getexif().get(274, 1) != 1:
                result["issues"] = ["exif_orientation_requires_explicit_source_transform"]
                return result
            rgba = opened.convert("RGBA")
            image = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        result.update(issues=["invalid_or_unsupported_image"], error=str(error))
        return result
    if rotation:
        image = image.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                                 270: Image.Transpose.ROTATE_90}[rotation])
    result["processing_image_width"], result["processing_image_height"] = image.size
    base = Path(cache_dir) if cache_dir is not None else scratch_dir / "abbyy-artifacts"
    base.mkdir(parents=True, exist_ok=True)
    directory = base / result_id
    can_reuse = use_cache and settings["cache_reuse_allowed"]
    start = time.perf_counter()
    if can_reuse and directory.is_dir():
        cached = _cached(directory, config_sha)
        if cached is not None:
            event("ocr.cache_lookup", time.perf_counter() - start, provider="abbyy", cache_hit=True,
                  result_id=result_id)
            return cached
    event("ocr.cache_lookup", time.perf_counter() - start, provider="abbyy", cache_hit=False,
          result_id=result_id)
    if directory.exists():
        directory = base / (result_id + ".attempt-" + uuid.uuid4().hex[:12])
    directory.mkdir(exist_ok=False)
    processed = directory / "input.png"
    image.save(processed, format="PNG")
    result["processing_image_sha256"] = _sha(processed)
    timeout = float(os.environ.get("ORIA_ABBYY_TIMEOUT_SECONDS", "120"))
    try:
        with _serial_cli(timeout):
            observation = _launch(executable, processed.resolve(), _LANGUAGES[language], directory.resolve(), timeout)
        if observation.get("returncode") != 0 or not (directory / "result.pdf").is_file():
            result["issues"].append("abbyy_cli_" + observation["status"])
        else:
            _read_pdf(directory / "result.pdf", image, result, rotation)
            result["status"] = "recognized" if result["text_raw"] else "rejected"
            if not result["text_raw"]:
                result["issues"].append("no_text_recognized")
    except (OSError, TimeoutError, ValueError) as error:
        result.update(error=str(error))
        result["issues"].append("abbyy_execution_or_export_failed")
        event("ocr.provider_failure", 0, provider="abbyy", status="failed", error_type=type(error).__name__)
    raw_files = {name: _sha(directory / name) for name in ("input.png", "result.pdf", "report.xml")
                 if (directory / name).is_file()}
    result["raw_artifact_ref"] = {"directory": str(directory.resolve()), "files": raw_files}
    (directory / "normalized.json").write_text(_json(result) + "\n", encoding="utf-8")
    files = {**raw_files, "normalized.json": _sha(directory / "normalized.json")}
    (directory / "manifest.json").write_text(_json({"config_sha256": config_sha, "files": files}) + "\n", encoding="utf-8")
    return result
