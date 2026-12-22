"""Stable identities and source locations for the K1 preparation pipeline."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

PIPELINE_VERSION = "oria.knowledge.k1.v1.3-closure"
PARSER_VERSION = "pdfplumber-0.11.9+lxml-6.1.1+explicit-ocr-provider:k1.6"
CHUNKER_VERSION = "semantic-complete-rows:k1.2"


def chunk_linkage(record: dict) -> dict:
    result = {k: record.get(k) for k in ("element_ids", "table_id", "logical_table_id", "row_range", "cell_ids", "note_ids", "context_note_ids", "headers", "figure_id", "caption_relation", "source_review_ref", "applicability_scope", "issues", "k1_usable")}
    # Historical chunks retain their original linkage shape. New projection
    # fields are bound whenever present, including an explicitly empty value.
    for key in ("source_units", "primary_text", "source_condition_texts", "source_context_texts", "source_fields", "merged_cells", "table_text_renderer_version", "table_extraction_method"):
        if key in record:
            result[key] = record[key]
    return result


class SourceRegion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_sha256: str
    page_index: int | None = None
    page_number: int | None = None
    coordinate_space: Literal["cropbox_rotated_display", "image_top_left", "html_dom", "json_pointer"]
    page_width: float | None = None
    page_height: float | None = None
    page_unit: Literal["pt", "px"] | None = None
    bbox_norm: list[float] | None = None
    xpath: str | None = None
    json_pointer: str | None = None
    original_bbox: list[float] | None = None
    transform: dict[str, Any] | None = None

    @model_validator(mode="after")
    def check_location(self) -> "SourceRegion":
        if not re.fullmatch(r"[0-9a-f]{64}", self.source_sha256):
            raise ValueError("invalid source SHA-256")
        if self.coordinate_space in {"cropbox_rotated_display", "image_top_left"}:
            if not self.page_width or not self.page_height or not math.isfinite(self.page_width) or not math.isfinite(self.page_height) or self.page_width <= 0 or self.page_height <= 0:
                raise ValueError("source display dimensions required")
            if self.page_unit != ("pt" if self.coordinate_space == "cropbox_rotated_display" else "px"):
                raise ValueError("coordinate units do not match source")
            box = self.bbox_norm
            if box is None or len(box) != 4 or not all(math.isfinite(v) and 0 <= v <= 1 for v in box):
                raise ValueError("invalid normalized bounding box")
            if box[0] >= box[2] or box[1] >= box[3]:
                raise ValueError("empty source region")
            if self.coordinate_space == "cropbox_rotated_display":
                if self.page_index is None or self.page_index < 0 or self.page_number != self.page_index + 1:
                    raise ValueError("physical page index/number mismatch")
        elif self.coordinate_space == "html_dom" and not self.xpath:
            raise ValueError("HTML XPath required")
        elif self.coordinate_space == "json_pointer" and self.json_pointer is None:
            raise ValueError("JSON pointer required")
        return self


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def identity(kind: str, *parts: Any) -> str:
    return f"{kind}:" + hashlib.sha256(canonical_json(parts).encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def source_path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("source path leaves project root")
    rel = path.relative_to(root.resolve()).as_posix()
    if not rel.startswith(("data/knowledge/", "eval/knowledge/")):
        raise ValueError("K1 only reads frozen knowledge or explicit evaluation fixtures")
    return path


def clean_text(text: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", text.replace("\x00", "")).strip()


def normalized_identity(text: str) -> str:
    # Preserve suffixes, capacities, PCB punctuation and negation.
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def token_estimate(text: str) -> int:
    """Explicit approximate budget, not a provider tokenizer or billed tokens."""
    cjk = sum("\u3400" <= c <= "\u9fff" or "\u3040" <= c <= "\u30ff" for c in text)
    other = "".join(c for c in text if not ("\u3400" <= c <= "\u9fff" or "\u3040" <= c <= "\u30ff"))
    return cjk + math.ceil(len(other.encode("utf-8")) / 4)


def language_of(text: str) -> str:
    """Conservative body-script triage; reviewed language spans remain separate."""
    if not text.strip():
        return "und"
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u3400-\u9fff]", text):
        # Han alone cannot reliably establish simplified/traditional orthography.
        return "zh"
    words = re.findall(r"[A-Za-z]{2,}", text)
    prose = {"the", "and", "is", "not", "with", "for", "support", "supports", "memory", "install", "before", "only", "this", "when", "use", "must"}
    if any(w.casefold() in prose for w in words):
        return "en"
    if words and len(words) > 15:
        return "und"
    return "zxx"


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(canonical_json(row) + "\n" for row in rows), encoding="utf-8")
