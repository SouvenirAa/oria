"""Conservative ruled-grid recovery from real OCR boxes, without filling values.

Supports axis-aligned dark rules or light rules on shaded cells. A raster grid is
structural evidence only; headers/units/footnotes and OCR text still need review.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image

VERSION = "ruled-ocr-grid:k1.1"


def _bands(values: list[int]) -> list[float]:
    groups: list[list[int]] = []
    for value in values:
        if not groups or value > groups[-1][-1] + 1:
            groups.append([])
        groups[-1].append(value)
    return [(group[0] + group[-1]) / 2 for group in groups]


def _recover(image: Image.Image, words: list[dict], color: str, header_rows: int) -> dict:
    width, height = image.size
    mask = bytearray(max(p) < 100 if color == "dark" else min(p) >= 245
                     for p in image.convert("RGB").get_flattened_data())
    # At least 55% of a whole axis must carry a rule; short/disjoint grids are
    # outside this baseline and must be cropped into explicit table regions.
    xs = _bands([x for x in range(width) if sum(mask[y * width + x] for y in range(height)) / height >= .55])
    ys = _bands([y for y in range(height) if sum(mask[y * width:(y + 1) * width]) / width >= .55])
    result = {"rule_color": color, "x_rules_px": xs, "y_rules_px": ys,
              "cells": [], "rows": [], "headers": [], "structural_issues": []}
    if len(xs) < 2 or len(ys) < 2 or min(b-a for a,b in zip(xs,xs[1:])) < 8 or min(b-a for a,b in zip(ys,ys[1:])) < 8:
        result["structural_issues"].append("no_reliable_axis_aligned_grid")
        return result
    nr, nc = len(ys) - 1, len(xs) - 1
    if nr * nc > 2000:
        result["structural_issues"].append("grid_too_fragmented")
        return result
    parent = list(range(nr * nc))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(a, b):
        parent[root(a)] = root(b)

    def boundary(axis, fixed, start, end):
        # Exclude rule intersections; inspect actual pixel coverage, not a
        # guessed cell value or a manually supplied table answer.
        indexes = range(max(0, int(start) + 3), min(height if axis == "v" else width, int(end) - 2))
        fixed = max(0, min(width - 1 if axis == "v" else height - 1, round(fixed)))
        samples = [mask[j * width + fixed] if axis == "v" else mask[fixed * width + j] for j in indexes]
        return sum(samples) / len(samples) if samples else 0

    for r in range(nr):
        for c in range(nc):
            for axis, neighbor, fixed, start, end in (
                ("v", r * nc + c + 1, xs[c + 1], ys[r], ys[r + 1]),
                ("h", (r + 1) * nc + c, ys[r + 1], xs[c], xs[c + 1]),
            ):
                if (axis == "v" and c + 1 == nc) or (axis == "h" and r + 1 == nr):
                    continue
                coverage = boundary(axis, fixed, start, end)
                if coverage <= .15:
                    join(r * nc + c, neighbor)
                elif coverage < .85:
                    result["structural_issues"].append("ambiguous_partial_rule")
    for r in range(nr):
        if min(boundary("v", xs[0], ys[r], ys[r+1]), boundary("v", xs[-1], ys[r], ys[r+1])) < .85:
            result["structural_issues"].append("open_outer_boundary")
    for c in range(nc):
        if min(boundary("h", ys[0], xs[c], xs[c+1]), boundary("h", ys[-1], xs[c], xs[c+1])) < .85:
            result["structural_issues"].append("open_outer_boundary")
    components: dict[int, list[tuple[int, int]]] = {}
    for r in range(nr):
        for c in range(nc):
            components.setdefault(root(r * nc + c), []).append((r,c))
    for positions in components.values():
        r0, c0 = map(min, zip(*positions))
        r1, c1 = map(max, zip(*positions))
        if len(positions) != (r1-r0+1) * (c1-c0+1):
            result["structural_issues"].append("non_rectangular_merge")
            continue
        box = [xs[c0], ys[r0], xs[c1+1], ys[r1+1]]
        result["cells"].append({"row_index": r0, "column_index": c0,
                                "rowspan": r1-r0+1, "colspan": c1-c0+1,
                                "is_header": r0 < header_rows,
                                "bbox": box, "bbox_norm": [v / s for v,s in zip(box,(width,height,width,height))],
                                "text": "", "words": [], "review_status": "pending"})
    unassigned = []
    for word in words:
        x0,y0,x1,y1 = word["bbox"]
        cx,cy = (x0+x1)/2,(y0+y1)/2
        candidates = [cell for cell in result["cells"] if cell["bbox"][0] <= cx < cell["bbox"][2] and cell["bbox"][1] <= cy < cell["bbox"][3]]
        if len(candidates) != 1:
            unassigned.append(word)
            continue
        cell = candidates[0]
        a,b,c,d = cell["bbox"]
        overlap = max(0,min(x1,c)-max(x0,a)) * max(0,min(y1,d)-max(y0,b))
        if x1 <= x0 or y1 <= y0 or overlap / ((x1-x0)*(y1-y0)) < .8:
            unassigned.append(word)
            continue
        cell["words"].append(word)
    for cell in result["cells"]:
        cell["words"].sort(key=lambda w: (w["bbox"][1],w["bbox"][0]))
        cell["text"] = " ".join(w["text_raw"] if "text_raw" in w else w["text"] for w in cell["words"])
        if not cell["words"]:
            result["structural_issues"].append("empty_cell_unverified")
    result["cells"].sort(key=lambda cell: (cell["row_index"],cell["column_index"]))
    if unassigned:
        result["structural_issues"].append("words_outside_or_crossing_cells")
    result["unassigned_words"] = unassigned
    grid = [[None] * nc for _ in range(nr)]
    for index,cell in enumerate(result["cells"]):
        cell["cell_id"] = f"cell-{index}"
        for r in range(cell["row_index"],cell["row_index"]+cell["rowspan"]):
            for c in range(cell["column_index"],cell["column_index"]+cell["colspan"]):
                grid[r][c] = cell
    result["headers"] = [" / ".join(dict.fromkeys(grid[r][c]["text"] for r in range(min(header_rows,nr)) if grid[r][c])) for c in range(nc)]
    result["rows"] = [{"row_index": r-header_rows, "grid_row_index": r, "values": [cell["text"] if cell else None for cell in grid[r]], "cell_ids": [cell["cell_id"] if cell else None for cell in grid[r]], "inherited": [bool(cell and (r != cell["row_index"] or c != cell["column_index"])) for c,cell in enumerate(grid[r])], "bbox": [xs[0],ys[r],xs[-1],ys[r+1]], "bbox_norm": [xs[0]/width,ys[r]/height,xs[-1]/width,ys[r+1]/height]} for r in range(header_rows,nr)]
    result.update(row_count=len(result["rows"]), grid_row_count=nr, column_count=nc, header_rows=header_rows,
                  bbox=[xs[0],ys[0],xs[-1],ys[-1]],
                  bbox_norm=[xs[0]/width,ys[0]/height,xs[-1]/width,ys[-1]/height])
    if header_rows > nr:
        result["structural_issues"].append("header_rows_exceed_detected_grid")
    result["structural_issues"] = sorted(set(result["structural_issues"]))
    return result


def recover_ruled_table(image_path: Path, ocr_result: dict, *, header_rows: int = 0,
                        rule_color: str = "auto") -> dict:
    """Return a pending table from one explicit raster table region.

    ``header_rows`` is an explicit source-layout choice, never inferred as fact.
    All boxes remain in the unmodified input-image frame used by the OCR adapter.
    Multi-table pages and skew/perspective require separate routing/correction.
    """
    if rule_color not in {"auto", "dark", "light"} or type(header_rows) is not int or header_rows < 0:
        raise ValueError("invalid rule color or header row count")
    data = Path(image_path).read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    result = {"parser_version": VERSION, "source_image_sha256": sha,
              "coordinate_space": "image_top_left", "page_unit": "px",
              "review_status": "pending", "facts_approved": False, "eligible_for_import": False,
              "issues": ["ocr_and_table_semantics_require_review"], "status": "rejected",
              "cells": [], "rows": [], "headers": []}
    with Image.open(image_path) as image:
        image.load()
        width,height = image.size
        result.update(image_width=width,image_height=height)
        if ocr_result.get("source_sha256") != sha or (ocr_result.get("image_width"),ocr_result.get("image_height")) != (width,height):
            result["issues"].append("ocr_image_identity_mismatch")
            return result
        if ocr_result.get("status") != "recognized" or not ocr_result.get("words"):
            result["issues"].append("no_actual_ocr_words")
            return result
        options = [_recover(image,ocr_result["words"],color,header_rows) for color in (["dark","light"] if rule_color == "auto" else [rule_color])]
    chosen = min(options,key=lambda r: (not bool(r["cells"]),bool(r["structural_issues"]),len(r["structural_issues"]),-sum(bool(c["words"]) for c in r["cells"])))
    result.update(chosen)
    result["status"] = "structure_recovered_pending_review" if not chosen["structural_issues"] else "structure_uncertain"
    result["issues"] += chosen["structural_issues"]
    result["ocr_result_id"] = ocr_result.get("result_id")
    result["config"] = {"header_rows":header_rows,"rule_color":rule_color,"rule_projection_fraction":.55,"present_boundary_fraction":.85,"absent_boundary_fraction":.15}
    result["table_id"] = hashlib.sha256(json.dumps([VERSION,sha,result["ocr_result_id"],result["config"]],sort_keys=True).encode()).hexdigest()
    return result
