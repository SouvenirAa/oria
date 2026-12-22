"""Native source adapters. Extraction never approves a hardware fact."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .contracts import PARSER_VERSION, SourceRegion, clean_text, identity, language_of
from .ocr_provider import recognize
from .telemetry import measure


def _coarse_ocr_location(line: dict, result: dict) -> tuple[dict, list[str]]:
    if line.get("coordinate_precision") == "block":
        return ({"coordinate_precision": "block", "precise_highlight_available": False},
                ["ocr_word_highlight_unavailable_block_only"])
    if line.get("coordinate_status") != "whole_image_fallback":
        return {}, []
    return ({"coordinate_status": "whole_image_fallback",
             "coordinate_precision": "whole_source_region", "precise_highlight_available": False},
            ["ocr_precise_highlight_unavailable", *[i for i in result.get("issues", [])
              if i in {"coordinate_mapping_unverified_use_whole_image", "non_upright_export_word_requires_review",
                       "non_upright_export_word_use_whole_image"}]])


def _non_table_ocr_lines(result: dict, tables: list[dict]):
    """Remove only words explicitly assigned to a successfully adapted native table."""
    accepted = {t["native_table_index"] for t in tables if "native_table_index" in t}
    for original in result.get("lines", []):
        if not accepted:
            yield original
            continue
        indices = set(original.get("native_table_indices", []))
        if indices and indices <= accepted:
            continue
        words = original.get("words", [])
        kept = [w for w in words if not (set(w.get("native_table_indices", [])) and
                                        set(w["native_table_indices"]) <= accepted)]
        if len(kept) == len(words):
            yield original
        elif kept:
            # Character/word ownership comes from PDF MCIDs, never a guessed cell boundary.
            boxes = [w["bbox"] for w in kept]
            bbox = [min(v[0] for v in boxes), min(v[1] for v in boxes),
                    max(v[2] for v in boxes), max(v[3] for v in boxes)]
            text = " ".join(w["text"] for w in kept)
            yield {**original, "text": text, "text_raw": text, "words": kept, "bbox": bbox,
                   "bbox_norm": [v/s for v, s in zip(bbox, (result["image_width"], result["image_height"],
                                                         result["image_width"], result["image_height"]))],
                   "native_table_indices": []}


def _isolate_unclaimed_ocr_tables(tables: list[dict]) -> None:
    """A declared subject crop does not establish the subject of other page tables."""
    for table in tables:
        if (table.get("extraction_method") in {"abbyy_tagged_pdf_table", "paddle_html_table"}
                and "declared_crop_bbox_norm" not in table):
            table["document_scope_inheritance_allowed"] = False
            table["subject_scope_review_status"] = "pending"
            table["issues"] = sorted(set(table.get("issues", [])) | {"auto_ocr_table_subject_scope_unverified"})


def _element(document: dict, kind: str, text: str, regions: list[dict], **extra: Any) -> dict:
    return {
        "element_id": identity("element", document["document_id"], kind, regions, text),
        "element_type": kind,
        "text": clean_text(text),
        "source_regions": [SourceRegion.model_validate(r).model_dump(exclude_none=True) for r in regions],
        "language_detected": language_of(text),
        "extraction_method": "native",
        "review_status": "pending",
        **extra,
    }


def _dom_region(tree: Any, node: Any, sha: str) -> dict:
    return {"source_sha256": sha, "coordinate_space": "html_dom", "xpath": tree.getpath(node)}


def _html_text_segments(node: Any) -> list[str]:
    """Preserve explicit BR boundaries for source-reviewed shared-note selections."""
    segments = [""]
    def visit(current):
        segments[-1] += current.text or ""
        for child in current:
            if isinstance(child.tag, str):
                if child.tag.lower() == "br":
                    segments.append("")
                else:
                    visit(child)
            segments[-1] += child.tail or ""
    visit(node)
    return [clean_text(value) for value in segments]


def _scoped_html_notes(main: Any, tree: Any, document: dict, profile: dict):
    """Reintroduce only reviewed note segments, with exact source and target anchors."""
    from .contracts import text_sha256
    elements, observations, issues = [], [], []
    for spec in profile.get("scope_inclusions", []):
        try:
            nodes = main.cssselect(spec["selector"])
            if len(nodes) != 1:
                raise ValueError("scoped_note_source_not_unique")
            node = nodes[0]
            raw = clean_text(" ".join(node.itertext()))
            if text_sha256(raw) != spec["source_text_sha256"]:
                raise ValueError("scoped_note_source_text_changed")
            parts = _html_text_segments(node)
            indices = spec.get("segment_indices", list(range(len(parts))))
            if (not indices or len(set(indices)) != len(indices) or
                    any(type(i) is not int or i < 0 or i >= len(parts) for i in indices)):
                raise ValueError("invalid_scoped_note_segment")
            targets = tree.xpath(spec["scope_source_xpath"])
            if (len(targets) != 1 or not hasattr(targets[0], "itertext") or
                    not (targets[0] is main or main in targets[0].iterancestors())):
                raise ValueError("scoped_note_target_not_unique_in_body")
            if text_sha256(clean_text(" ".join(targets[0].itertext()))) != spec["target_text_sha256"]:
                raise ValueError("scoped_note_target_text_changed")
            review = spec["source_review_ref"]
            if not review.get("path") or not re.fullmatch(r"[0-9a-f]{64}", review.get("sha256", "")):
                raise ValueError("scoped_note_review_identity_missing")
            region = _dom_region(tree, node, document["source_sha256"])
            region["transform"] = {"dom_br_segment_indices": indices, "source_node_text_sha256": text_sha256(raw)}
            note_id = identity("scoped-note", document["document_id"], region, indices)
            text = "\n".join(parts[i] for i in indices if parts[i])
            if not text:
                raise ValueError("scoped_note_empty_selection")
            elements.append(_element(document, "paragraph", text, [region], text_raw=raw,
                                     source_scope_note=True, scope_note_id=note_id,
                                     applies_to_source_regions=[_dom_region(tree, targets[0], document["source_sha256"])],
                                     source_review_ref=review, section_path=["Source-scoped notes", note_id]))
            observations.append({"note_id": note_id, "source_region": region,
                                 "applies_to_source_regions": elements[-1]["applies_to_source_regions"],
                                 "selected_text": text, "whole_original": raw,
                                 "source_review_ref": review, "status": "source_scoped_candidate"})
        except (ValueError, KeyError, TypeError, IndexError) as error:
            issues.append(str(error))
    return elements, observations, sorted(set(issues))


def _span_table(rows: list[list[dict]], document: dict, regions: list[dict], *, title: str = "", header_rows: int = 1, notes: list[dict] | None = None) -> dict:
    """Expand explicit spans only. Blank/dash/not-listed cells retain their meaning."""
    occupancy: dict[tuple[int, int], dict] = {}
    cells: list[dict] = []
    issues: list[str] = []
    for ri, row in enumerate(rows):
        ci = 0
        for raw in row:
            if "column_index" in raw:
                ci = int(raw["column_index"])
            while (ri, ci) in occupancy:
                ci += 1
            rowspan, colspan = max(1, int(raw.get("rowspan", 1))), max(1, int(raw.get("colspan", 1)))
            if ri + rowspan > len(rows):
                issues.append("source_rowspan_exceeds_physical_rows")
            cell = {"cell_id": identity("cell", document["document_id"], regions, ri, ci), "row_index": ri, "column_index": ci, "rowspan": rowspan, "colspan": colspan, "text": clean_text(raw.get("text", "")), "is_header": raw.get("is_header", ri < header_rows), "source_regions": raw.get("source_regions", regions)}
            for key in ("original_value", "ocr_words", "ocr_observation", "ocr_confidence", "text_raw", "text_corrected", "extraction_method"):
                if key in raw:
                    cell[key] = raw[key]
            cells.append(cell)
            for dr in range(rowspan):
                if ri + dr >= len(rows):
                    continue
                for dc in range(colspan):
                    position = ri + dr, ci + dc
                    if position in occupancy:
                        raise ValueError("overlapping table spans")
                    occupancy[position] = {"text": cell["text"], "cell_id": cell["cell_id"], "inherited_from": cell["cell_id"] if dr or dc else None}
            ci += colspan
    nrows = max((p[0] for p in occupancy), default=-1) + 1
    ncols = max((p[1] for p in occupancy), default=-1) + 1
    grid = [[occupancy.get((i, j), {"text": "", "cell_id": None, "inherited_from": None}) for j in range(ncols)] for i in range(nrows)]
    header_rows = min(header_rows, nrows)
    headers = []
    for ci in range(ncols):
        labels = []
        for ri in range(header_rows):
            val = grid[ri][ci]["text"]
            if val and (not labels or labels[-1] != val):
                labels.append(val)
        headers.append(" / ".join(labels))
    data = [{"row_index": i - header_rows, "values": [v["text"] for v in grid[i]], "cell_ids": [v["cell_id"] for v in grid[i]], "inheritance": [v["inherited_from"] for v in grid[i]], "note_ids": [n["note_id"] for n in (notes or [])]} for i in range(header_rows, nrows)]
    return {
        "table_id": identity("table", document["document_id"], regions), "logical_table_id": None,
        "document_id": document["document_id"], "document_version": document["document_version"],
        "parser_version": PARSER_VERSION, "title": title, "headers": headers,
        "header_rows": header_rows, "header_source": regions, "row_count": len(data), "column_count": ncols,
        "cells": cells, "rows": data, "notes": notes or [], "source_regions": regions,
        "review_status": "pending", "issues": sorted(set(issues)),
    }


def extract_html(path: Path, document: dict, profile: dict) -> dict:
    from lxml import etree, html

    parser = html.HTMLParser(no_network=True, recover=True, encoding=profile.get("encoding", "utf-8"))
    root = html.document_fromstring(path.read_bytes(), parser=parser)
    tree = root.getroottree()
    sha = document["source_sha256"]
    title = clean_text(" ".join(root.xpath("//title/text()")))
    if re.search(r"just a moment|attention required|request rejected|technical difficulties|access denied", title, re.I):
        return {"pages": [], "elements": [], "tables": [], "figures": [], "status": "no_body", "issues": ["access_or_error_page"], "title": title}
    selector = profile.get("body_selector")
    if selector:
        selected = root.cssselect(selector)
        if not selected:
            return {"pages": [], "elements": [], "tables": [], "figures": [], "status": "no_body", "issues": ["body_selector_not_found"], "title": title}
        main = selected[0]
    else:
        selected = root.xpath("//main|//article")
        main = selected[0] if selected else root.find("body")
        if main is None:
            main = root
    # Work on the source tree so serialized XPath locations resolve against the archive.
    excluded = set(main.xpath(".//script|.//style|.//nav|.//header|.//footer|.//noscript|.//template"))
    scoped_exclusions = []
    for item in profile.get("scope_exclusions", []):
        for node in main.cssselect(item["selector"]):
            excluded.add(node)
            scoped_exclusions.append({"source_region": _dom_region(tree, node, sha), "selector": item["selector"], "reason": item["reason"], "status": "excluded_pending_scope_review"})
    def visible_text(node: Any) -> str:
        values = [str(n) for n in node.xpath(".//text()") if n.getparent() not in excluded and not any(a in excluded for a in n.getparent().iterancestors())]
        # alt is archived manufacturer-authored text, not OCR or inferred
        # image semantics. Keep its representation explicit in the text.
        values.extend("[image alt: " + n.get("alt") + "]" for n in node.xpath(".//img[@alt]") if n.get("alt", "").strip() and not any(a in excluded for a in n.iterancestors()))
        return clean_text(" ".join(values))
    elements, tables, figures = [], [], []
    section: list[str] = []
    for node in main.iter():
        if node in excluded or any(a in excluded for a in node.iterancestors()):
            continue
        tag = str(node.tag).lower()
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            txt = visible_text(node)
            if txt:
                level = int(tag[1]); section = section[:level - 1] + [txt]
                elements.append(_element(document, "heading", txt, [_dom_region(tree, node, sha)], section_path=list(section)))
        elif tag in {"p", "li", "dt", "dd", "blockquote"} and not any(a.tag in {"table", "li", "blockquote"} for a in node.iterancestors()):
            txt = visible_text(node)
            if txt:
                elements.append(_element(document, "paragraph", txt, [_dom_region(tree, node, sha)], section_path=list(section)))
    chosen_tables = main.cssselect(profile["table_selector"]) if profile.get("table_selector") else main.xpath(".//table")
    for index, node in enumerate(chosen_tables):
        if node in excluded or any(a in excluded for a in node.iterancestors()):
            continue
        trs = node.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr")
        header_rows = profile.get("header_rows", 0)
        if not header_rows:
            for tr in trs:
                if tr.xpath("./th") and not tr.xpath("./td"):
                    header_rows += 1
                else:
                    break
        header_rows = max(1, header_rows)
        rows = [[{"text": visible_text(cell), "rowspan": cell.get("rowspan", 1), "colspan": cell.get("colspan", 1), "is_header": cell.tag == "th", "source_regions": [_dom_region(tree, cell, sha)]} for cell in tr.xpath("./th|./td")] for tr in trs]
        caption = clean_text(" ".join(node.xpath("./caption//text()")))
        preceding = node.xpath("preceding::*[self::h1 or self::h2 or self::h3 or self::h4][1]")
        title_text = caption or (visible_text(preceding[0]) if preceding else title)
        # Footnote selection is a versioned source profile, not a gold answer.
        note_nodes = main.cssselect(profile["notes_selector"]) if profile.get("notes_selector") else node.xpath("./tfoot/tr|following-sibling::*[1][self::p or self::small]")
        notes = [{"note_id": identity("note", document["document_id"], _dom_region(tree, n, sha)), "text": visible_text(n), "applies_to": "table", "source_regions": [_dom_region(tree, n, sha)]} for n in note_nodes if visible_text(n)]
        table = _span_table(rows, document, [_dom_region(tree, node, sha)], title=title_text, header_rows=header_rows, notes=notes)
        table["section_path"] = [title_text]; table["source_table_index"] = index
        tables.append(table)
    for node in main.xpath(".//img"):
        if node in excluded or any(a in excluded for a in node.iterancestors()):
            continue
        parent = node.getparent()
        figure_parent = next((a for a in node.iterancestors() if a.tag == "figure"), None)
        caps = figure_parent.xpath("./figcaption") if figure_parent is not None else []
        caption = visible_text(caps[0]) if caps else ""
        region = _dom_region(tree, node, sha)
        figures.append({"figure_id": identity("figure", document["document_id"], region), "document_id": document["document_id"], "document_version": document["document_version"], "source_regions": [region], "asset_source_url": node.get("src") or node.get("data-src"), "alt": node.get("alt", ""), "caption": caption, "caption_regions": [_dom_region(tree, n, sha) for n in caps], "caption_relation": "explicit_figure_child" if caps else "unconfirmed", "ocr_text": None, "visual_description": None, "reviewed_description": None, "review_status": "pending", "issues": [] if caps else ["caption_not_confirmed"]})
    if not elements and not tables:
        txt = visible_text(main)
        if txt:
            elements.append(_element(document, "paragraph", txt, [_dom_region(tree, main, sha)], section_path=[title]))
    scoped_notes, scoped_inclusions, inclusion_issues = _scoped_html_notes(main, tree, document, profile)
    elements.extend(scoped_notes)
    body_length = sum(len(x["text"]) for x in elements) + sum(len(c["text"]) for t in tables for c in t["cells"])
    status = "usable" if body_length >= profile.get("min_body_characters", 30) else "no_body"
    if inclusion_issues and status == "usable":
        status = "partial"
    return {"pages": [], "elements": elements, "tables": tables, "figures": figures, "status": status,
            "issues": inclusion_issues, "title": title, "excluded_regions": scoped_exclusions,
            "scoped_inclusions": scoped_inclusions}


def pdf_region(page: Any, box: tuple | list, sha: str) -> dict:
    cx0, cy0, cx1, cy1 = page.cropbox
    width, height = cx1 - cx0, cy1 - cy0
    x0, y0, x1, y1 = box
    normalized = [max(0.0, min(1.0, (v - origin) / dimension)) for v, origin, dimension in zip((x0, y0, x1, y1), (cx0, cy0, cx0, cy0), (width, height, width, height))]
    return SourceRegion(source_sha256=sha, page_index=page.page_number - 1, page_number=page.page_number, coordinate_space="cropbox_rotated_display", page_width=width, page_height=height, page_unit="pt", bbox_norm=normalized, original_bbox=list(box), transform={"parser_coordinates": "pdfplumber_rotated_media_top_left", "cropbox": list(page.cropbox), "pdf_rotation": page.rotation}).model_dump(exclude_none=True)


def _pdf_table(table: Any, page: Any, document: dict, header_rows: int) -> dict:
    from pdfplumber.utils import extract_text
    # Restore both axes from actual cell rectangles. A missing value in the
    # library's grid can mean a vertical merge, not an empty cell or colspan.
    xs = sorted({round(v, 3) for box in table.cells for v in (box[0], box[2])})
    ys = sorted({round(v, 3) for box in table.cells for v in (box[1], box[3])})
    cells: list[list[dict]] = [[] for _ in ys[:-1]]
    for box in sorted(table.cells, key=lambda b: (b[1], b[0])):
        ci, ce = xs.index(round(box[0], 3)), xs.index(round(box[2], 3))
        ri, re_ = ys.index(round(box[1], 3)), ys.index(round(box[3], 3))
        # pdfplumber.crop keeps any overlapping glyph; tall font boxes can
        # overlap the next ruled row. Assign real characters by centre so a
        # neighbouring feature or connector cannot enter this cell.
        x0, top, x1, bottom = box
        chars = [ch for ch in page.chars if x0 <= (ch["x0"] + ch["x1"])/2 < x1 and top <= (ch["top"] + ch["bottom"])/2 < bottom]
        text = extract_text(chars, layout=False) or ""
        cells[ri].append({"text": text, "column_index": ci, "colspan": ce - ci, "rowspan": re_ - ri, "source_regions": [pdf_region(page, box, document["source_sha256"])]})
    return _span_table(cells, document, [pdf_region(page, table.bbox, document["source_sha256"])], header_rows=header_rows)


def _declared_ocr_tables(path: Path, document: dict, profile: dict, output: Path, *, page_number: int | None = None) -> tuple[list[dict], list[dict]]:
    """Run real OCR on explicitly declared table crops, retaining all raw data."""
    from PIL import Image
    from .contracts import canonical_json, file_sha256
    from .ocr_adapter import build_ocr_table, make_region_mapper
    from .ocr_tables import recover_ruled_table

    tables, observations = [], []
    for i, spec in enumerate(profile.get("ocr_tables", [])):
        if spec.get("page_number") != page_number:
            continue
        output.mkdir(parents=True, exist_ok=True)
        scratch = output / "ocr-work"
        scratch.mkdir(exist_ok=True)
        box = spec["bbox_norm"]
        # Validate the crop before a renderer or OCR engine sees it.
        SourceRegion(source_sha256=document["source_sha256"], coordinate_space="image_top_left", page_width=1, page_height=1, page_unit="px", bbox_norm=box)
        artifact = output / f"{document['source_sha256']}-p{page_number or 0}-table-{i}.png"
        with measure("raster.render_save", page_number=page_number, purpose="declared_table"):
            if page_number is not None:
                import pypdfium2 as pdfium
                with pdfium.PdfDocument(str(path)) as pdf:
                    page = pdf[page_number - 1]
                    width, height = page.get_size()
                    scale = min(profile.get("render_dpi", 300)/72, 10000/max((box[2]-box[0])*width, (box[3]-box[1])*height))
                    raster = page.render(scale=scale, crop=(box[0]*width, (1-box[3])*height, (1-box[2])*width, box[1]*height)).to_pil()
            else:
                with Image.open(path) as image:
                    width, height = image.size
                    raster = image.crop(tuple(round(v*s) for v,s in zip(box,(width,height,width,height))))
            raster.save(artifact)
        ocr_profile = profile
        if profile.get("ocr_provider") == "paddle_api":
            ocr_profile = {**profile, "paddle_options": {
                **profile.get("paddle_options", {}), "useLayoutDetection": False,
                "promptLabel": "table", "maxNewTokens": 2048,
                **spec.get("paddle_options", {})}}
        if profile.get("ocr_provider") == "qwen_api":
            ocr_profile = {**profile, "qwen_options": {**profile.get("qwen_options", {}), "task": "table"}}
        ocr = recognize(artifact, ocr_profile, scratch)
        raw_path = artifact.with_suffix(".ocr.json")
        raw_path.write_text(canonical_json(ocr)+"\n", encoding="utf-8")
        mapper = make_region_mapper(document, image_width=raster.width, image_height=raster.height,
                                    target_coordinate_space="cropbox_rotated_display" if page_number else "image_top_left",
                                    target_width=width, target_height=height, page_index=page_number-1 if page_number else None,
                                    crop_bbox_norm=box, source_image_sha256=file_sha256(artifact))
        kwargs = {"raw_ocr_ref": {"path": raw_path.relative_to(output.parent).as_posix(), "sha256": file_sha256(raw_path)},
                  "external_header_rows": spec.get("external_header_rows"), "notes": spec.get("notes"),
                  "title": spec.get("title", "")}
        native_table_route = (ocr.get("engine") == "abbyy.finereader.desktop_cli" and
                              (bool(ocr.get("native_tables")) or ocr.get("native_table_status") == "pending_no_table"))
        if native_table_route:
            from .abbyy_tables import build_abbyy_tables
            with measure("tables.adapt_native_pdf", page_number=page_number):
                adaptation = build_abbyy_tables(ocr, document, mapper, span_builder=_span_table,
                                                header_rows=spec.get("header_rows", 0), **kwargs)
            adapted_tables = adaptation["tables"]
            adapted_status = "adapted_pending_review" if adapted_tables else "pending_no_table"
            adapted_issues = adaptation["issues"] + [d["reason"] for d in ocr.get("native_table_diagnostics", [])]
            recovered_path = artifact.with_suffix(".native-table-adaptation.json")
            recovered_path.write_text(canonical_json(adaptation)+"\n", encoding="utf-8")
        elif profile.get("ocr_provider") in {"paddle_api", "qwen_api"}:
            from .paddle_tables import build_paddle_tables
            table_options = ({"extraction_method": "qwen_html_table", "adapter_version": "qwen-html-table:k1.1", "coordinate_precision": "whole_source_region"}
                             if profile.get("ocr_provider") == "qwen_api" else {})
            with measure("tables.adapt_spans", page_number=page_number):
                adaptation = build_paddle_tables(ocr, document, mapper, span_builder=_span_table,
                                                header_rows=spec.get("header_rows", 0), **table_options, **kwargs)
            adapted_tables = adaptation["tables"]
            adapted_status = "adapted_pending_review" if adapted_tables else "pending_no_table"
            adapted_issues = adaptation["issues"]
            recovered_path = artifact.with_suffix(".table-adaptation.json")
            recovered_path.write_text(canonical_json(adaptation)+"\n", encoding="utf-8")
        else:
            with measure("tables.recover_grid", page_number=page_number):
                recovered = recover_ruled_table(artifact, ocr, header_rows=spec.get("header_rows", 0), rule_color=spec.get("rule_color", "auto"))
            recovered_path = artifact.with_suffix(".grid.json")
            recovered_path.write_text(canonical_json(recovered)+"\n", encoding="utf-8")
            with measure("tables.adapt_spans", page_number=page_number):
                adapted = build_ocr_table(recovered, document, mapper, span_builder=_span_table,
                                          ocr_result=ocr, **kwargs)
            adapted_tables = [adapted["table"]] if adapted["table"] else []
            adapted_status, adapted_issues = adapted["status"], adapted["adaptation"]["issues"]
        for table in adapted_tables:
            table.update(physical_page=page_number, source_table_index=i, declared_crop_bbox_norm=box,
                         context_origin=spec.get("context_origin"), context_required=spec.get("context_required", False))
            tables.append(table)
        observations.append({"page_number": page_number, "page_index": page_number-1 if page_number else None,
                             "page_route": "declared_table_ocr", "status": adapted_status,
                             "ocr_engine": ocr.get("engine"), "ocr_status": ocr.get("status"),
                             "ocr_config_sha256": ocr.get("config_sha256"),
                             "derived_image": artifact.relative_to(output.parent).as_posix(), "derived_image_sha256": file_sha256(artifact),
                             "raw_ocr_ref": raw_path.relative_to(output.parent).as_posix(),
                             "structure_ref": recovered_path.relative_to(output.parent).as_posix(),
                             **({"grid_ref": recovered_path.relative_to(output.parent).as_posix()} if recovered_path.name.endswith(".grid.json") else {}),
                             "source_region_bbox_norm": box, "issues": adapted_issues})
    return tables, observations


def extract_pdf(path: Path, document: dict, profile: dict, output: Path, pages: list[int] | None = None) -> dict:
    import pdfplumber

    elements, tables, figures, page_records, issues = [], [], [], [], []
    sha = document["source_sha256"]
    with pdfplumber.open(path) as pdf:
        selected = pages or list(range(1, len(pdf.pages) + 1))
        if any(p < 1 or p > len(pdf.pages) for p in selected):
            raise ValueError("selected physical PDF page outside source")
        for number in selected:
            source_page = pdf.pages[number - 1]
            page = source_page.crop(source_page.cropbox, strict=False)
            page.rotation = source_page.rotation
            text = page.extract_text(layout=False) or ""
            bad_text = "(cid:" in text or text.count("\ufffd") > 3
            words = page.extract_words()
            table_settings = profile.get("table_settings", {})
            detected = page.find_tables(table_settings)
            regions_to_skip = []
            for ti, table in enumerate(detected):
                if len(table.rows) < 2:
                    continue
                header_rows = profile.get("header_rows", 1)
                for continuation in profile.get("continuations", []):
                    if number in continuation["pages"] and ti == continuation.get("table_index", 0):
                        header_rows = continuation.get("header_rows", header_rows)
                normalized = _pdf_table(table, source_page, document, header_rows)
                normalized["source_table_index"] = ti
                normalized["physical_page"] = number
                tables.append(normalized)
                regions_to_skip.append(table.bbox)
            # Group actual text lines; never mix table row words into narrative chunks.
            line_groups: dict[int, list[dict]] = {}
            for word in words:
                if any(x0 <= word["x0"] and word["x1"] <= x1 and top <= word["top"] and word["bottom"] <= bottom for x0, top, x1, bottom in regions_to_skip):
                    continue
                key = round(word["top"] / 3)
                line_groups.setdefault(key, []).append(word)
            for _, group in sorted(line_groups.items()):
                group.sort(key=lambda w: w["x0"])
                line = " ".join(w["text"] for w in group)
                box = [min(w["x0"] for w in group), min(w["top"] for w in group), max(w["x1"] for w in group), max(w["bottom"] for w in group)]
                try:
                    region = pdf_region(source_page, box, sha)
                except ValueError:
                    issues.append(f"page_{number}:invalid_native_region")
                    continue
                elements.append(_element(document, "paragraph", line, [region], section_path=[f"page {number}"], issues=["text_encoding_review_required"] if bad_text else []))
            page_text_elements = [e for e in elements if e["source_regions"][0].get("page_number") == number]
            note_specs = [n for n in profile.get("note_regions", []) if n["page_number"] == number]
            notes = []
            for note in note_specs:
                cx0, cy0, cx1, cy1 = source_page.cropbox
                x0, y0, x1, y1 = note["bbox_norm"]
                box = (cx0 + x0 * (cx1 - cx0), cy0 + y0 * (cy1 - cy0), cx0 + x1 * (cx1 - cx0), cy0 + y1 * (cy1 - cy0))
                note_text = source_page.crop(box, strict=False).extract_text() or ""
                regions = [pdf_region(source_page, box, sha)]
                notes.append({"note_id": identity("note", document["document_id"], regions), "text": clean_text(note_text), "applies_to": note.get("applies_to", "page_context_unresolved"), "scope_hint": note.get("scope_hint"), "scope_review_status": "pending", "source_regions": regions})
            if not note_specs:
                for e in page_text_elements:
                    if re.match(r"(?i)^(?:\*|notes?\b|娉╗:锛歕d ]|澶囨敞|鍌欒ɑ|updated\b)", e["text"]):
                        notes.append({"note_id": identity("note", document["document_id"], e["source_regions"]), "text": e["text"], "applies_to": "page_context_unresolved", "scope_review_status": "pending", "source_regions": e["source_regions"]})
            for table in [t for t in tables if t.get("physical_page") == number]:
                above = [e for e in page_text_elements if e["source_regions"][0]["bbox_norm"][3] <= table["source_regions"][0]["bbox_norm"][1]]
                table["title"] = " | ".join(e["text"] for e in above[-3:]) or document.get("title", "")
                table["section_path"] = [table["title"]]
                table["notes"] = notes
                for row in table["rows"]:
                    cells = [c for c in table["cells"] if c["cell_id"] in row["cell_ids"]]
                    def overlaps(note: dict) -> bool:
                        for nr in note["source_regions"]:
                            for cell in cells:
                                for cr in cell["source_regions"]:
                                    a,b,c,d = nr["bbox_norm"]
                                    x,y,z,w = cr["bbox_norm"]
                                    if max(0, min(c,z)-max(a,x)) * max(0, min(d,w)-max(b,y)) >= .5 * (c-a)*(d-b):
                                        return True
                        return False
                    row["note_ids"] = [n["note_id"] for n in notes if n["applies_to"] == "table" or overlaps(n)]
                    row["context_note_ids"] = [n["note_id"] for n in notes if n["note_id"] not in row["note_ids"]]
            for ii, im in enumerate(page.images):
                box = (im["x0"], im["top"], im["x1"], im["bottom"])
                try:
                    region = pdf_region(source_page, box, sha)
                except ValueError:
                    continue
                figures.append({"figure_id": identity("figure", document["document_id"], region), "document_id": document["document_id"], "document_version": document["document_version"], "source_regions": [region], "caption": None, "caption_relation": "unconfirmed", "ocr_text": None, "visual_description": None, "reviewed_description": None, "review_status": "pending", "issues": ["image_semantics_not_reviewed"], "source_image_index": ii})
            empty_tables = bool(detected) and all(not clean_text(c["text"]) for t in tables if t.get("physical_page") == number for c in t["cells"])
            route = "native"
            if len(re.sub(r"\s", "", text)) < profile.get("ocr_threshold", 25) or bad_text or (empty_tables and len(text) < 200) or number in profile.get("force_ocr_pages", []):
                route = "ocr"
                ocr_elements, ocr_meta, ocr_tables = ocr_pdf_page(path, source_page, document, profile, output)
                page_records.append(ocr_meta)
                # Native and OCR representations are alternatives, not duplicated evidence.
                elements = [e for e in elements if e["source_regions"][0].get("page_number") != number]
                elements.extend(ocr_elements)
                tables = [t for t in tables if t.get("physical_page") != number or any(clean_text(c["text"]) for c in t["cells"])]
                tables.extend(ocr_tables)
            else:
                # A live text header does not make a raster body native text.
                cw = source_page.cropbox[2] - source_page.cropbox[0]
                ch = source_page.cropbox[3] - source_page.cropbox[1]
                for im in page.images:
                    area = (im["x1"] - im["x0"]) * (im["bottom"] - im["top"])
                    inside = [w for w in words if im["x0"] <= w["x0"] and w["x1"] <= im["x1"] and im["top"] <= w["top"] and w["bottom"] <= im["bottom"]]
                    if area < cw * ch * 0.12 or sum(len(w["text"]) for w in inside) >= 25:
                        continue
                    box = pdf_region(source_page, (im["x0"], im["top"], im["x1"], im["bottom"]), sha)["bbox_norm"]
                    region_elements, observation, region_tables = ocr_pdf_page(path, source_page, document, {**profile, "ocr_region_bbox_norm": box}, output)
                    elements.extend(region_elements)
                    tables.extend(region_tables)
                    page_records.append(observation)
                    route = "mixed"
                page_records.append({"page_index": number - 1, "page_number": number, "page_route": route, "text_quality": "native_text_available", "table_count": sum(t.get("physical_page") == number for t in tables), "figure_count": len(page.images), "status": "parsed"})
    for number in selected:
        extra_tables, observations = _declared_ocr_tables(path, document, profile, output, page_number=number)
        # A successful declared crop replaces its whole-page OCR alternative.
        # Preserve the raw observation and explicit suppression record; other
        # physical pages and tables outside the declared region remain intact.
        superseded = []
        for table in tables:
            if table.get("extraction_method") not in {"paddle_html_table", "abbyy_tagged_pdf_table"} or table.get("physical_page") != number:
                continue
            for declared in extra_tables:
                x0, y0, x1, y1 = declared["declared_crop_bbox_norm"]
                if any(r.get("page_number") == number and
                       x0 <= r["bbox_norm"][0] and r["bbox_norm"][2] <= x1 and
                       y0 <= r["bbox_norm"][1] and r["bbox_norm"][3] <= y1
                       for r in table["source_regions"]):
                    superseded.append(table["table_id"])
                    break
        if superseded:
            tables = [t for t in tables if t["table_id"] not in superseded]
            observations.append({"page_number": number, "page_index": number-1,
                                 "page_route": "declared_table_deduplication",
                                 "status": "alternate_ocr_tables_superseded",
                                 "superseded_table_ids": superseded,
                                 "replacement_table_ids": [t["table_id"] for t in extra_tables]})
        tables.extend(extra_tables)
        page_records.extend(observations)
        if any(spec.get("page_number") == number for spec in profile.get("ocr_tables", [])):
            _isolate_unclaimed_ocr_tables([t for t in tables if t.get("physical_page") == number])
        for table in extra_tables:
            if table.get("extraction_method") == "abbyy_tagged_pdf_table":
                # The crop can also contain a caption or footnote. Native MCID
                # ownership above removes table words without discarding that text.
                continue
            x0,y0,x1,y1 = table["declared_crop_bbox_norm"]
            elements = [e for e in elements if not (e.get("extraction_method") == "ocr" and any(
                r.get("page_number") == number and not (profile.get("ocr_provider") == "qwen_api" and r.get("transform", {}).get("coordinate_status") == "whole_image_fallback") and x0 <= r["bbox_norm"][0] and r["bbox_norm"][2] <= x1 and y0 <= r["bbox_norm"][1] and r["bbox_norm"][3] <= y1
                for r in e["source_regions"]))]
    ocr_failures = [p for p in page_records if p.get("status") in {"ocr_rejected", "ocr_no_text", "ocr_quality_pending", "pending_no_table"}]
    if ocr_failures:
        issues.append("ocr_execution_or_source_quality_failure")
    status = "partial" if ocr_failures and (elements or tables) else "parse_failed" if ocr_failures else "usable" if elements or tables else "no_body"
    return {"pages": page_records, "elements": elements, "tables": tables, "figures": figures, "status": status, "issues": issues, "total_source_pages": len(pdf.pages)}


def ocr_pdf_page(path: Path, page: Any, document: dict, profile: dict, output: Path) -> tuple[list[dict], dict, list[dict]]:
    import pypdfium2 as pdfium

    output.mkdir(parents=True, exist_ok=True)
    (output / "ocr-work").mkdir(exist_ok=True)
    from .contracts import canonical_json, file_sha256
    crop_norm = profile.get("ocr_region_bbox_norm", [0, 0, 1, 1])
    crop_key = identity("region", crop_norm).split(":")[1][:12]
    image_path = output / f"{document['source_sha256']}-p{page.page_number}-{crop_key}.png"
    pdf = pdfium.PdfDocument(str(path))
    pdf_page = pdf[page.page_number - 1]
    width, height = pdf_page.get_size()
    x0, y0, x1, y1 = crop_norm
    requested_scale = profile.get("render_dpi", 300) / 72
    scale = min(requested_scale, profile.get("max_render_side_px", 10000) / max((x1 - x0) * width, (y1 - y0) * height))
    with measure("raster.render_save", page_number=page.page_number):
        rendered = pdf_page.render(scale=scale, crop=(x0 * width, (1 - y1) * height, (1 - x1) * width, y0 * height)).to_pil()
        rendered.save(image_path)
    pdf.close()
    result = recognize(image_path, profile, output / "ocr-work")
    observation_path = image_path.with_suffix(".ocr.json")
    observation_path.write_text(canonical_json(result) + "\n", encoding="utf-8")
    tables, table_issues = [], []
    if profile.get("ocr_provider") == "paddle_api" or result.get("native_tables"):
        from .ocr_adapter import make_region_mapper
        from .paddle_tables import build_paddle_tables
        from .abbyy_tables import build_abbyy_tables
        mapper = make_region_mapper(document, image_width=rendered.width, image_height=rendered.height,
                                    target_coordinate_space="cropbox_rotated_display", target_width=width,
                                    target_height=height, page_index=page.page_number-1,
                                    crop_bbox_norm=crop_norm, source_image_sha256=file_sha256(image_path))
        builder = build_abbyy_tables if result.get("native_tables") else build_paddle_tables
        adapted = builder(result, document, mapper, span_builder=_span_table,
                          raw_ocr_ref={"path": observation_path.relative_to(output.parent).as_posix(), "sha256": file_sha256(observation_path)},
                          header_rows=profile.get("header_rows", 0))
        tables, table_issues = adapted["tables"], adapted["issues"]
        for ti, table in enumerate(tables):
            table.update(physical_page=page.page_number, source_table_index=ti)
    table_blocks = {t.get("ocr_block_id") for t in tables}
    elements = []
    for line in _non_table_ocr_lines(result, tables):
        if line.get("block_label") == "table" and line.get("block_id") in table_blocks:
            continue
        box = line.get("bbox") or line.get("bbox_px")
        if not box:
            continue
        local = line.get("bbox_norm") or [box[0] / rendered.width, box[1] / rendered.height, box[2] / rendered.width, box[3] / rendered.height]
        norm = [x0 + local[0] * (x1 - x0), y0 + local[1] * (y1 - y0), x0 + local[2] * (x1 - x0), y0 + local[3] * (y1 - y0)]
        location, location_issues = _coarse_ocr_location(line, result)
        region = SourceRegion(source_sha256=document["source_sha256"], page_index=page.page_number - 1, page_number=page.page_number, coordinate_space="cropbox_rotated_display", page_width=width, page_height=height, page_unit="pt", bbox_norm=norm, original_bbox=box, transform={"source_image_width": rendered.width, "source_image_height": rendered.height, "render_dpi_requested": profile.get("render_dpi", 300), "render_dpi_effective": scale * 72, "source_region_bbox_norm": crop_norm, "ocr_transform": result.get("transform"), "rotation": profile.get("ocr_rotation", 0), **location}).model_dump(exclude_none=True)
        elements.append(_element(document, "paragraph", line["text"], [region], extraction_method="ocr", text_raw=line["text"], text_corrected=None, ocr_engine=result.get("engine"), ocr_engine_version=result.get("engine_version"), ocr_confidence=line.get("confidence"), ocr_processing=result.get("config_sha256"), issues=["ocr_content_review_required", *location_issues, *(["ocr_quality_blocked"] if result.get("quality_blocked") else [])]))
    meta = {"page_index": page.page_number - 1, "page_number": page.page_number, "page_route": "ocr" if crop_norm == [0, 0, 1, 1] else "region_ocr", "text_quality": "ocr_review_pending", "status": "parsed_pending_review" if elements else "ocr_rejected" if result.get("status") == "rejected" else "ocr_no_text", "ocr_engine": result.get("engine"), "ocr_status": result.get("status"), "ocr_config_sha256": result.get("config_sha256"), "ocr_observation": observation_path.relative_to(output.parent).as_posix(), "derived_image": image_path.relative_to(output.parent).as_posix(), "derived_image_sha256": file_sha256(image_path), "render_dpi_effective": scale * 72, "source_region_bbox_norm": crop_norm, "table_count": 0, "figure_count": len(page.images)}
    meta["table_count"] = len(tables)
    meta["table_adaptation_issues"] = table_issues
    meta["ocr_issues"] = result.get("issues", [])
    meta["native_table_status"] = result.get("native_table_status")
    meta["native_table_diagnostics"] = result.get("native_table_diagnostics", [])
    if tables and meta["status"] == "ocr_no_text":
        meta["status"] = "parsed_pending_review"
    if result.get("quality_blocked") or result.get("native_table_diagnostics") or table_issues:
        meta["status"] = "ocr_quality_pending"
    return elements, meta, tables


def extract_json(path: Path, document: dict, profile: dict) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    pointer = profile.get("json_pointer", "")
    selected = data
    for part in pointer.strip("/").split("/") if pointer else []:
        token = part.replace("~1", "/").replace("~0", "~")
        selected = selected[int(token)] if isinstance(selected, list) else selected[token]
    region = {"source_sha256": document["source_sha256"], "coordinate_space": "json_pointer", "json_pointer": pointer}
    tables, elements = [], []
    if isinstance(selected, list) and selected and all(isinstance(x, dict) for x in selected):
        columns = profile.get("columns") or list(dict.fromkeys(k for row in selected for k in row))
        rows = [[{"text": key, "is_header": True} for key in columns]]
        for ri, row in enumerate(selected):
            cells = []
            for key in columns:
                value = row.get(key)
                text = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else "" if value is None else str(value)
                if "<" in text and ">" in text:
                    from lxml import html
                    try:
                        text = " ".join(html.fragment_fromstring(text, create_parent=True).itertext())
                    except ValueError:
                        pass
                field_pointer = pointer.rstrip("/") + "/" + str(ri) + "/" + key.replace("~", "~0").replace("/", "~1")
                cells.append({"text": text, "source_regions": [{**region, "json_pointer": field_pointer}], "original_value": value})
            rows.append(cells)
        tables.append(_span_table(rows, document, [region], title=profile.get("table_title", "Source records")))
    elif isinstance(selected, (dict, list)):
        elements.append(_element(document, "paragraph", json.dumps(selected, ensure_ascii=False), [region]))
    else:
        elements.append(_element(document, "paragraph", str(selected), [region]))
    return {"pages": [], "elements": elements, "tables": tables, "figures": [], "status": "usable" if elements or tables else "no_body", "issues": []}


def extract_image(path: Path, document: dict, profile: dict, output: Path) -> dict:
    from PIL import Image

    with Image.open(path) as image:
        width, height = image.size
    (output / "ocr-work").mkdir(parents=True, exist_ok=True)
    result = recognize(path, profile, output / "ocr-work")
    tables, table_issues = [], []
    if result.get("native_tables") or (profile.get("ocr_provider") == "paddle_api" and not profile.get("ocr_tables")):
        from .contracts import canonical_json, file_sha256
        from .ocr_adapter import make_region_mapper
        from .paddle_tables import build_paddle_tables
        from .abbyy_tables import build_abbyy_tables
        observation_path = output / f"{document['source_sha256']}.ocr.json"
        observation_path.write_text(canonical_json(result)+"\n", encoding="utf-8")
        builder = build_abbyy_tables if result.get("native_tables") else build_paddle_tables
        adapted = builder(result, document, make_region_mapper(document, image_width=width,
                                      image_height=height, source_image_sha256=file_sha256(path)),
                                      span_builder=_span_table, header_rows=profile.get("header_rows", 0),
                                      raw_ocr_ref={"path": observation_path.relative_to(output.parent).as_posix(), "sha256": file_sha256(observation_path)})
        tables, table_issues = adapted["tables"], adapted["issues"]
    table_blocks = {t.get("ocr_block_id") for t in tables}
    elements = []
    for line in _non_table_ocr_lines(result, tables):
        if line.get("block_label") == "table" and line.get("block_id") in table_blocks:
            continue
        box = line.get("bbox") or line.get("bbox_px")
        if not box:
            continue
        location, location_issues = _coarse_ocr_location(line, result)
        region = SourceRegion(source_sha256=document["source_sha256"], coordinate_space="image_top_left", page_width=width, page_height=height, page_unit="px", bbox_norm=line.get("bbox_norm") or [box[0] / width, box[1] / height, box[2] / width, box[3] / height], original_bbox=box, transform={**(result.get("transform") or {}), **location}).model_dump(exclude_none=True)
        elements.append(_element(document, "paragraph", line["text"], [region], extraction_method="ocr", text_raw=line["text"], text_corrected=None, ocr_engine=result.get("engine"), ocr_engine_version=result.get("engine_version"), ocr_confidence=line.get("confidence"), ocr_processing=result.get("config_sha256"), issues=["ocr_content_review_required", *location_issues]))
    declared_tables, observations = _declared_ocr_tables(path, document, profile, output)
    superseded = []
    for table in tables:
        for declared in declared_tables:
            x0, y0, x1, y1 = declared["declared_crop_bbox_norm"]
            if any(x0 <= region["bbox_norm"][0] and region["bbox_norm"][2] <= x1 and
                   y0 <= region["bbox_norm"][1] and region["bbox_norm"][3] <= y1
                   for region in table["source_regions"]):
                superseded.append(table["table_id"])
                break
    if superseded:
        tables = [t for t in tables if t["table_id"] not in superseded]
        observations.append({"page_route": "declared_table_deduplication",
                             "status": "alternate_ocr_tables_superseded",
                             "superseded_table_ids": superseded,
                             "replacement_table_ids": [t["table_id"] for t in declared_tables]})
    tables.extend(declared_tables)
    if profile.get("ocr_tables"):
        _isolate_unclaimed_ocr_tables(tables)
    for table in tables:
        if "declared_crop_bbox_norm" not in table:
            continue
        if table.get("extraction_method") == "abbyy_tagged_pdf_table":
            # A coarse/mixed paragraph can still include a subset of the table.
            # Keep it for review, but never count it as independent approved evidence.
            for element in elements:
                if any(a["bbox_norm"][0] < c["bbox_norm"][2] and c["bbox_norm"][0] < a["bbox_norm"][2]
                       and a["bbox_norm"][1] < c["bbox_norm"][3] and c["bbox_norm"][1] < a["bbox_norm"][3]
                       for a in element["source_regions"] for c in table["source_regions"]):
                    element["issues"] = sorted(set(element.get("issues", [])) | {"overlapping_ocr_representations_pending_review"})
            continue
        x0,y0,x1,y1 = table["declared_crop_bbox_norm"]
        elements = [e for e in elements if not any(not (profile.get("ocr_provider") == "qwen_api" and r.get("transform", {}).get("coordinate_status") == "whole_image_fallback") and x0 <= r["bbox_norm"][0] and r["bbox_norm"][2] <= x1 and y0 <= r["bbox_norm"][1] and r["bbox_norm"][3] <= y1 for r in e["source_regions"])]
    failed = (result.get("status") == "rejected" or result.get("quality_blocked") or
              bool(result.get("native_table_diagnostics")) or bool(table_issues) or
              any(o["status"] == "pending_no_table" for o in observations))
    return {"pages": [{"page_route": "image_ocr", "ocr": result}, *observations], "elements": elements, "tables": tables, "figures": [], "status": "partial" if failed and (elements or tables) else "parse_failed" if failed else "usable" if elements or tables else "no_body", "issues": table_issues}
