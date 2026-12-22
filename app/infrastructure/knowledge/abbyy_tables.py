"""Read pending table structure from ABBYY tagged PDF, never from guessed rules."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
from typing import Callable

from .contracts import SourceRegion, clean_text
from .ocr import _map_box

VERSION = "abbyy-native-pdf-table:k1.1"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _walk(node: dict):
    yield node
    for child in node.get("children", []):
        yield from _walk(child)


def _mcids(node: dict) -> list[int]:
    values = [m for child in _walk(node) for m in child.get("mcids", [])]
    if any(type(m) is not int or m < 0 for m in values):
        raise ValueError("invalid_native_mcid")
    return sorted(set(values))


def _rows(node: dict) -> list[dict]:
    rows = []
    for child in node.get("children", []):
        kind = child.get("type")
        if kind == "TR":
            rows.append(child)
        elif kind in {"THead", "TBody", "TFoot"}:
            rows.extend(_rows(child))
        elif kind not in {"Caption"}:
            raise ValueError("unsupported_native_table_child")
    return rows


def parse_tagged_tables(tree: list[dict], chars: list[dict], *, page_width: float,
                        page_height: float, image_width: int, image_height: int,
                        rotation: int = 0) -> dict:
    """Single-page native tree to rows; character boxes are text extents, not cells."""
    from pdfplumber.utils import extract_text
    if (type(rotation) is not int or rotation not in (0, 90, 180, 270)
            or any(not math.isfinite(v) or v <= 0 for v in
                   (page_width, page_height, image_width, image_height))):
        raise ValueError("invalid_native_source_frame")
    processing_width, processing_height = ((image_height, image_width) if rotation in (90, 270)
                                            else (image_width, image_height))
    tables, diagnostics, used_mcids = [], [], set()
    nodes = [n for top in tree for n in _walk(top) if n.get("type") == "Table"]
    if len(nodes) > 128:
        return {"native_tables": [], "native_table_diagnostics": [{"reason": "too_many_native_tables"}],
                "native_table_status": "pending_no_table"}
    for ti, node in enumerate(nodes):
        try:
            if any(n.get("type") == "Table" for c in node.get("children", []) for n in _walk(c)):
                raise ValueError("nested_native_table")
            raw_rows = _rows(node)
            if not raw_rows or len(raw_rows) > 512:
                raise ValueError("empty_or_oversize_native_rows")
            occupied, rows, local_mcids = set(), [], set()
            for ri, row in enumerate(raw_rows):
                parsed, ci = [], 0
                if any(c.get("type") not in {"TD", "TH"} for c in row.get("children", [])):
                    raise ValueError("unsupported_native_row_child")
                for cell in row.get("children", []):
                    while (ri, ci) in occupied:
                        ci += 1
                    attrs = cell.get("attributes", {})
                    if any(k in attrs for k in ("RowSpan", "ColSpan")) and attrs.get("O") != "Table":
                        raise ValueError("native_span_attribute_owner_not_table")
                    rs, cs = attrs.get("RowSpan", 1), attrs.get("ColSpan", 1)
                    if (type(rs) is not int or type(cs) is not int or min(rs, cs) < 1
                            or ri + rs > len(raw_rows) or ci + cs > 128):
                        raise ValueError("invalid_native_span")
                    positions = {(r, c) for r in range(ri, ri + rs) for c in range(ci, ci + cs)}
                    if positions.intersection(occupied):
                        raise ValueError("overlapping_native_spans")
                    occupied.update(positions)
                    ids = _mcids(cell)
                    if set(ids).intersection(local_mcids | used_mcids):
                        raise ValueError("native_mcid_shared_between_cells_or_tables")
                    actual = [c for c in chars if c.get("mcid") in ids]
                    if set(ids) != {c.get("mcid") for c in actual}:
                        raise ValueError("native_mcid_missing_text")
                    local_mcids.update(ids)
                    text = extract_text(actual) or ""
                    if actual:
                        box = [min(c["x0"] for c in actual), min(c["top"] for c in actual),
                               max(c["x1"] for c in actual), max(c["bottom"] for c in actual)]
                        if (not all(math.isfinite(v) for v in box) or not
                                0 <= box[0] < box[2] <= page_width + .1 or not
                                0 <= box[1] < box[3] <= page_height + .1):
                            raise ValueError("native_text_outside_export_frame")
                        px = [box[0] / page_width * processing_width,
                              box[1] / page_height * processing_height,
                              box[2] / page_width * processing_width,
                              box[3] / page_height * processing_height]
                        norm = _map_box(px, image_width, image_height, rotation)["bbox_norm"]
                    else:
                        norm = [0., 0., 1., 1.]
                    parsed.append({"text": clean_text(text), "text_raw": text, "text_corrected": None,
                                   "row_index": ri, "column_index": ci, "rowspan": rs, "colspan": cs,
                                   "tag": cell["type"], "raw_attributes": deepcopy(attrs), "mcids": ids,
                                   "bbox_norm": norm, "coordinate_precision": "text_extent" if actual else "whole_source_region",
                                   "precise_highlight_available": False, "cell_boundary_available": False,
                                   "confidence": None, "review_status": "pending"})
                    ci += cs
                rows.append(parsed)
            if not occupied:
                raise ValueError("empty_native_grid")
            columns = max(c for _, c in occupied) + 1
            if any((ri, ci) not in occupied for ri in range(len(rows)) for ci in range(columns)):
                raise ValueError("native_grid_has_gaps")
            # A caption may live below the Table tag; it is not a data cell.
            cell_boxes = [c["bbox_norm"] for row in rows for c in row if c["mcids"]]
            bbox = [min(c[0] for c in cell_boxes), min(c[1] for c in cell_boxes),
                    max(c[2] for c in cell_boxes), max(c[3] for c in cell_boxes)] if cell_boxes else [0., 0., 1., 1.]
            tables.append({"native_table_index": ti, "rows": rows, "row_count": len(rows),
                           "column_count": columns, "mcids": sorted(local_mcids), "bbox_norm": bbox,
                           "coordinate_precision": "text_extent" if cell_boxes else "whole_source_region",
                           "precise_highlight_available": False, "cell_boundary_available": False,
                           "issues": [], "review_status": "pending"})
            used_mcids.update(local_mcids)
        except (ValueError, KeyError, TypeError, IndexError) as error:
            diagnostics.append({"native_table_index": ti, "reason": str(error)})
    return {"native_tables": tables, "native_table_diagnostics": diagnostics,
            "native_table_status": "partial_pending_review" if tables and diagnostics else
            "parsed_pending_review" if tables else "pending_no_table" if diagnostics else "no_table"}


def enrich_native_tables(ocr_result: dict, pdf_path: Path | None = None) -> dict:
    """Return a new derived observation without modifying a sealed PDF/cache."""
    import pdfplumber
    result = deepcopy(ocr_result)
    result.update(native_tables=[], native_table_diagnostics=[], native_table_status="no_table")
    if result.get("engine") != "abbyy.finereader.desktop_cli" or result.get("status") != "recognized":
        result["native_table_status"] = "not_applicable"
        return result
    if result.get("alignment_verification", {}).get("status") != "verified":
        result.update(native_table_status="pending_no_table",
                      native_table_diagnostics=[{"reason": "native_coordinate_mapping_unverified"}])
        return result
    try:
        if pdf_path is None:
            ref = result["raw_artifact_ref"]
            pdf_path = Path(ref["directory"]) / "result.pdf"
            if _sha(pdf_path) != ref["files"]["result.pdf"]:
                raise ValueError("native_pdf_hash_mismatch")
        pdf_path = Path(pdf_path)
        expected_pdf = result.get("raw_artifact_ref", {}).get("files", {}).get("result.pdf")
        if expected_pdf is not None and _sha(pdf_path) != expected_pdf:
            raise ValueError("native_pdf_hash_mismatch")
        identity = {"version": VERSION, "code_sha256": _sha(Path(__file__)),
                    "export_pdf_sha256": _sha(pdf_path), "source_image_sha256": result["source_sha256"],
                    "ocr_result_id": result["result_id"], "new_ocr_performed": False}
        with pdfplumber.open(pdf_path) as pdf:
            if len(pdf.pages) != 1:
                raise ValueError("native_multi_page_export_not_supported")
            page = pdf.pages[0]
            result.update(parse_tagged_tables(page.structure_tree, page.chars,
                          page_width=page.width, page_height=page.height,
                          image_width=result["image_width"], image_height=result["image_height"],
                          rotation=result["config"].get("clockwise_pre_rotation", 0)))
        identity["native_tables_sha256"] = hashlib.sha256(json.dumps(result["native_tables"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result["native_table_parser"] = identity
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        result.update(native_table_status="pending_no_table",
                      native_table_diagnostics=[{"reason": str(error)}])
    return result


def build_abbyy_tables(ocr_result: dict, document: dict, region_mapper: Callable, *,
                       span_builder: Callable, raw_ocr_ref: str | dict, header_rows: int = 0,
                       external_header_rows: list[list[dict]] | None = None,
                       notes: list[dict] | None = None, title: str = "") -> dict:
    """Validated native grid to shared IR. Coordinates remain honest text extents."""
    out = {"tables": [], "issues": [], "diagnostics": [], "status": "no_table",
           "adapter_version": VERSION, "facts_approved": False, "eligible_for_import": False}
    if (ocr_result.get("engine") != "abbyy.finereader.desktop_cli"
            or ocr_result.get("status") != "recognized" or ocr_result.get("quality_blocked")):
        out.update(status="pending_no_table", issues=["ocr_not_recognized_or_quality_blocked"])
        return out
    try:
        frame = SourceRegion.model_validate(region_mapper([0, 0, 1, 1])).model_dump(exclude_none=True)
        expected = (frame.get("transform") or {}).get("source_image_sha256") or document["source_sha256"]
        if frame["source_sha256"] != document["source_sha256"] or expected != ocr_result["source_sha256"]:
            raise ValueError("ocr_input_source_identity_mismatch")
        parser = ocr_result.get("native_table_parser", {})
        digest = hashlib.sha256(json.dumps(ocr_result.get("native_tables", []), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        expected_pdf = ocr_result.get("raw_artifact_ref", {}).get("files", {}).get("result.pdf")
        if expected_pdf is not None and parser.get("export_pdf_sha256") != expected_pdf:
            raise ValueError("native_parser_pdf_identity_mismatch")
        if (parser.get("version") != VERSION or parser.get("code_sha256") != _sha(Path(__file__))
                or parser.get("source_image_sha256") != ocr_result["source_sha256"]
                or parser.get("ocr_result_id") != ocr_result.get("result_id")
                or parser.get("native_tables_sha256") != digest):
            raise ValueError("native_table_parser_identity_mismatch")
        if type(header_rows) is not int or header_rows < 0:
            raise ValueError("invalid_header_row_count")
        def context(value):
            item = deepcopy(value)
            regions = [SourceRegion.model_validate(v).model_dump(exclude_none=True) for v in item.get("source_regions", [])]
            observation = item.get("ocr_observation", {})
            ref = item.get("raw_ocr_ref", {})
            raw = item.get("text_corrected") if item.get("text_corrected") is not None else item.get("text_raw")
            if (not regions or any(v["source_sha256"] != document["source_sha256"] for v in regions)
                    or observation.get("engine") != ocr_result.get("engine") or not observation.get("result_id")
                    or not observation.get("config_sha256") or not isinstance(ref, dict)
                    or not ref.get("path") or not isinstance(ref.get("sha256"), str) or len(ref["sha256"]) != 64
                    or not isinstance(raw, str) or clean_text(item.get("text", "")) != clean_text(raw)):
                raise ValueError("invalid_native_external_context")
            if item.get("text_corrected") is not None and (not item.get("corrections") or not item.get("source_review_ref")):
                raise ValueError("native_context_correction_without_review")
            return item
        external = [[context(c) for c in row] for row in (external_header_rows or [])]
        context_notes = [context(n) for n in (notes or [])]
    except (ValueError, KeyError, TypeError) as error:
        out.update(status="pending_no_table", issues=[str(error)])
        return out
    for native in ocr_result.get("native_tables", []):
        try:
            if native.get("issues") or header_rows > len(native["rows"]):
                raise ValueError("native_table_or_header_not_reliable")
            rows = deepcopy(native["rows"])
            for ri, row in enumerate(rows):
                for cell in row:
                    region = SourceRegion.model_validate(region_mapper(cell["bbox_norm"])).model_dump(exclude_none=True)
                    region.setdefault("transform", {}).update(coordinate_precision=cell["coordinate_precision"],
                                                              cell_boundary_available=False, precise_highlight_available=False)
                    cell.update(source_regions=[region], is_header=ri < header_rows or cell.get("tag") == "TH",
                                extraction_method="abbyy_tagged_pdf_table", raw_ocr_ref=deepcopy(raw_ocr_ref))
            all_rows = external + rows
            table_region = SourceRegion.model_validate(region_mapper(native["bbox_norm"])).model_dump(exclude_none=True)
            table_region.setdefault("transform", {}).update(coordinate_precision=native["coordinate_precision"],
                                                            cell_boundary_available=False, precise_highlight_available=False)
            table = span_builder(all_rows, document, [table_region], title=title,
                                 header_rows=len(external) + header_rows, notes=context_notes)
            if table.get("issues"):
                raise ValueError("native_span_builder_rejected_structure")
            for cell, raw in zip(table["cells"], [c for row in all_rows for c in row]):
                for key in ("mcids", "tag", "raw_attributes", "text_raw", "text_corrected", "raw_ocr_ref",
                            "ocr_observation", "corrections", "source_review_ref"):
                    if key in raw:
                        cell[key] = deepcopy(raw[key])
                cell.update(coordinate_precision=raw.get("coordinate_precision", "whole_source_region"),
                            cell_boundary_available=False, precise_highlight_available=False,
                            ocr_confidence=None, review_status="pending", facts_approved=False, eligible_for_import=False)
            table.update(native_table_index=native["native_table_index"], native_mcids=deepcopy(native["mcids"]),
                         extraction_method="abbyy_tagged_pdf_table", coordinate_precision=native["coordinate_precision"],
                         cell_boundary_available=False, precise_highlight_available=False,
                         native_table_parser=deepcopy(ocr_result.get("native_table_parser")),
                         ocr_metadata={key: deepcopy(ocr_result.get(key)) for key in
                                       ("engine", "engine_version", "result_id", "config_sha256", "source_sha256")},
                         raw_ocr_ref=deepcopy(raw_ocr_ref), adapter_version=VERSION,
                         review_status="pending", facts_approved=False, eligible_for_import=False,
                         issues=["ocr_content_review_required"])
            out["tables"].append(table)
        except (ValueError, KeyError, TypeError, IndexError) as error:
            out["issues"].append(str(error))
            out["diagnostics"].append({"native_table_index": native.get("native_table_index"), "reason": str(error)})
    out["status"] = "partial_pending_review" if out["tables"] and out["issues"] else "adapted_pending_review" if out["tables"] else "pending_no_table" if out["issues"] else "no_table"
    return out
