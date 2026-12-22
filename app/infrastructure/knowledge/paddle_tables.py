"""Pending Paddle HTML tables with honest table-region, not invented cell, boxes."""
from __future__ import annotations

from copy import deepcopy
import re
from typing import Callable

from lxml import etree, html

from .contracts import SourceRegion, clean_text

VERSION = "paddle-html-table:k1.1"


def _rows(markup: str, region: dict) -> list[list[dict]]:
    if not isinstance(markup, str) or not markup.strip() or len(markup) > 500_000:
        raise ValueError("empty_or_oversize_table_html")
    if re.search(r"<!DOCTYPE|<!ENTITY|<(?:script|style|iframe|svg)\b", markup, re.I):
        raise ValueError("unsafe_table_markup")
    # HTML parsers silently repair unclosed cells; do not approve such repairs.
    for tag in ("table", "tr", "td", "th"):
        if len(re.findall(r"<" + tag + r"\b", markup, re.I)) != len(re.findall(r"</" + tag + r"\s*>", markup, re.I)):
            raise ValueError("incomplete_table_markup")
    root = html.fragment_fromstring(markup, create_parent=True,
                                   parser=html.HTMLParser(no_network=True, recover=False))
    tables = root.xpath(".//table")
    if len(tables) != 1 or tables[0].xpath(".//table"):
        raise ValueError("nested_or_multiple_table_markup")
    rows = tables[0].xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")
    if not rows or len(rows) > 512:
        raise ValueError("empty_or_oversize_table_grid")
    occupied: set[tuple[int, int]] = set()
    output = []
    for ri, row in enumerate(rows):
        cells = row.xpath("./td|./th")
        if not cells:
            raise ValueError("empty_table_row")
        ci, parsed = 0, []
        for cell in cells:
            while (ri, ci) in occupied:
                ci += 1
            spans = []
            for attr in ("rowspan", "colspan"):
                value = cell.get(attr, "1")
                if not re.fullmatch(r"[1-9][0-9]{0,2}", value):
                    raise ValueError("invalid_table_span")
                spans.append(int(value))
            rowspan, colspan = spans
            if ri + rowspan > len(rows) or ci + colspan > 128:
                raise ValueError("table_span_outside_physical_grid")
            positions = {(r, c) for r in range(ri, ri + rowspan) for c in range(ci, ci + colspan)}
            if occupied.intersection(positions):
                raise ValueError("overlapping_table_spans")
            occupied.update(positions)
            raw = "".join(cell.itertext())
            parsed.append({"text": clean_text(raw), "text_raw": raw, "text_corrected": None,
                           "column_index": ci, "rowspan": rowspan, "colspan": colspan,
                           "is_header": cell.tag.lower() == "th", "source_regions": [deepcopy(region)],
                           "coordinate_precision": "table_region", "precise_highlight_available": False,
                           "ocr_confidence": None, "review_status": "pending"})
            ci += colspan
        output.append(parsed)
    ncols = max(c for _, c in occupied) + 1
    if any((ri, ci) not in occupied for ri in range(len(rows)) for ci in range(ncols)):
        raise ValueError("table_grid_has_undeclared_gaps")
    fingerprints = [tuple((v["text"], v["rowspan"], v["colspan"]) for v in row) for row in output]
    if len(fingerprints) >= 32 and len(set(fingerprints)) == 1:
        raise ValueError("repetitive_table_output")
    return output


def build_paddle_tables(ocr_result: dict, document: dict, region_mapper: Callable, *,
                        span_builder: Callable, raw_ocr_ref: str | dict,
                        header_rows: int = 0, external_header_rows: list[list[dict]] | None = None,
                        notes: list[dict] | None = None, title: str = "",
                        extraction_method: str = "paddle_html_table", adapter_version: str = VERSION,
                        coordinate_precision: str = "table_region") -> dict:
    """Convert observed HTML only; all output remains pending and non-importable.

    The mapper must identify the exact OCR input SHA when it maps a PDF/crop.
    External context needs its own same-engine observation, raw reference and
    same-document locator. It is never transferred from an ABBYY transcription.
    """
    result = {"tables": [], "issues": [], "diagnostics": [], "status": "no_table",
              "adapter_version": adapter_version, "facts_approved": False, "eligible_for_import": False}
    if ocr_result.get("status") != "recognized":
        result.update(status="pending_no_table", issues=["ocr_not_recognized"])
        return result
    if ocr_result.get("quality_blocked"):
        result.update(status="pending_no_table", issues=["ocr_quality_blocked"])
        return result
    try:
        frame = SourceRegion.model_validate(region_mapper([0, 0, 1, 1])).model_dump(exclude_none=True)
        expected_sha = (frame.get("transform") or {}).get("source_image_sha256") or document["source_sha256"]
        if frame["source_sha256"] != document["source_sha256"] or expected_sha != ocr_result.get("source_sha256"):
            raise ValueError("ocr_input_source_identity_mismatch")
        if type(header_rows) is not int or not 0 <= header_rows <= 512:
            raise ValueError("invalid_header_row_count")

        def context(item: dict) -> dict:
            item = deepcopy(item)
            regions = [SourceRegion.model_validate(v).model_dump(exclude_none=True)
                       for v in item.get("source_regions", [])]
            if not regions or any(v["source_sha256"] != document["source_sha256"] for v in regions):
                raise ValueError("external_context_source_mismatch")
            observation = item.get("ocr_observation", {})
            reference = item.get("raw_ocr_ref")
            if (observation.get("engine") != ocr_result.get("engine") or not observation.get("result_id")
                    or not observation.get("config_sha256") or not isinstance(reference, dict)
                    or not reference.get("path") or not re.fullmatch(r"[0-9a-f]{64}", reference.get("sha256", ""))):
                raise ValueError("external_context_ocr_identity_missing_or_wrong_engine")
            if item.get("text_corrected") is not None and (not item.get("corrections") or not item.get("source_review_ref")):
                raise ValueError("external_context_correction_without_review")
            value = item.get("text_corrected") if item.get("text_corrected") is not None else item.get("text_raw")
            if not isinstance(value, str) or clean_text(item.get("text", "")) != clean_text(value):
                raise ValueError("external_context_text_differs_from_observation")
            item.update(source_regions=regions, review_status="pending", facts_approved=False,
                        eligible_for_import=False, precise_highlight_available=False)
            return item

        external = [[context(c) for c in row] for row in (external_header_rows or [])]
        if any(not row for row in external):
            raise ValueError("empty_external_header_row")
        if any(type(c.get("column_index")) is not int or not 0 <= c["column_index"] < 128
               for row in external for c in row):
            raise ValueError("external_header_column_position_required")
        context_notes = [context(n) for n in (notes or [])]
    except (ValueError, KeyError, TypeError) as error:
        result.update(status="pending_no_table", issues=[str(error)])
        return result

    for block in ocr_result.get("blocks", []):
        raw_block = block.get("raw", block)
        label = block.get("block_label", raw_block.get("block_label"))
        markup = block.get("table_html") or block.get("block_content", raw_block.get("block_content", ""))
        if label != "table":
            continue
        block_id = block.get("block_id", raw_block.get("block_id"))
        try:
            if any("repetit" in issue or "degenera" in issue for issue in block.get("issues", [])):
                raise ValueError("repetitive_table_output")
            region = SourceRegion.model_validate(region_mapper(block["bbox_norm"])).model_dump(exclude_none=True)
            if region["source_sha256"] != document["source_sha256"]:
                raise ValueError("table_region_source_mismatch")
            region.setdefault("transform", {}).update(coordinate_precision=coordinate_precision,
                                                     precise_highlight_available=False)
            rows = _rows(markup, region)
            for row in rows:
                for cell in row:
                    cell["coordinate_precision"] = coordinate_precision
            if header_rows > len(rows):
                raise ValueError("header_rows_exceed_observed_table")
            raw_rows = deepcopy(external) + rows
            for row in raw_rows[:len(external) + header_rows]:
                for cell in row:
                    cell["is_header"] = True
            table = span_builder(raw_rows, document, [region], title=title,
                                 header_rows=len(external) + header_rows, notes=deepcopy(context_notes))
            if table.get("issues"):
                raise ValueError("span_builder_rejected_structure")
            for cell, raw in zip(table["cells"], [c for row in raw_rows for c in row]):
                for key in ("text_raw", "text_corrected", "corrections", "raw_ocr_ref", "ocr_observation",
                            "source_review_ref", "transcription_review_status"):
                    if key in raw:
                        cell[key] = deepcopy(raw[key])
                cell.update(coordinate_precision=coordinate_precision, precise_highlight_available=False,
                            ocr_confidence=None, review_status="pending", facts_approved=False,
                            eligible_for_import=False)
                cell.setdefault("raw_ocr_ref", deepcopy(raw_ocr_ref))
                cell.setdefault("extraction_method", raw.get("extraction_method", extraction_method))
            metadata = {key: deepcopy(ocr_result.get(key)) for key in (
                "engine", "engine_version", "engine_model_version", "engine_identity", "config_sha256",
                "config", "result_id", "source_sha256", "transform", "execution_identity_sha256")}
            metadata.update(raw_ocr_ref=deepcopy(raw_ocr_ref), confidence=None)
            table.update(ocr_block_id=block_id, raw_html=markup, extraction_method=extraction_method,
                         coordinate_precision=coordinate_precision, precise_highlight_available=False,
                         ocr_metadata=metadata, adapter_version=adapter_version, review_status="pending",
                         facts_approved=False, eligible_for_import=False, issues=["ocr_content_review_required"])
            table["header_source"] = [r for row in raw_rows[:len(external) + header_rows]
                                      for cell in row for r in cell["source_regions"]] or [region]
            result["tables"].append(table)
        except (ValueError, KeyError, TypeError, etree.LxmlError) as error:
            result["issues"].append(str(error))
            result["diagnostics"].append({"ocr_block_id": block_id, "status": "pending_no_table", "reason": str(error)})
    result["issues"] = sorted(set(result["issues"]))
    result["status"] = ("partial_pending_review" if result["issues"] else "adapted_pending_review") if result["tables"] else "pending_no_table" if result["issues"] else "no_table"
    return result
