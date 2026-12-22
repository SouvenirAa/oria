"""Pure pending OCR-grid to span-table adaptation; no extractor dependency."""
from __future__ import annotations

from copy import deepcopy
from collections import Counter
import json
import math
from typing import Callable

from .contracts import SourceRegion

VERSION = "ocr-span-adapter:k1.1"


def make_region_mapper(document: dict, *, image_width: int, image_height: int,
                       target_coordinate_space: str = "image_top_left",
                       target_width: float | None = None, target_height: float | None = None,
                       page_index: int | None = None, crop_bbox_norm=(0, 0, 1, 1),
                       source_image_sha256: str | None = None) -> Callable:
    """Map normalized *unmodified crop-image* boxes into a declared source frame.

    PDF target coordinates are already CropBox-rotated display coordinates. No
    second rotation is guessed here; the OCR adapter has undone pre-rotation.
    An image crop may similarly map into its original full image by crop_bbox_norm.
    """
    width = target_width if target_width is not None else image_width
    height = target_height if target_height is not None else image_height
    crop = list(crop_bbox_norm)
    if any(not math.isfinite(v) or v <= 0 for v in (image_width,image_height,width,height)):
        raise ValueError("positive image and target dimensions required")
    if len(crop) != 4 or not all(0 <= v <= 1 for v in crop) or crop[0] >= crop[2] or crop[1] >= crop[3]:
        raise ValueError("explicit nonempty normalized crop required")
    if target_coordinate_space not in {"image_top_left", "cropbox_rotated_display"}:
        raise ValueError("only explicit image/PDF display coordinates supported")
    if target_coordinate_space == "cropbox_rotated_display" and (page_index is None or page_index < 0):
        raise ValueError("PDF target needs physical page index")
    if target_coordinate_space == "cropbox_rotated_display" and (target_width is None or target_height is None):
        raise ValueError("PDF display dimensions cannot be inferred from raster pixels")

    def mapper(box):
        # Validate the input frame before composing the declared crop transform.
        SourceRegion(source_sha256=document["source_sha256"], coordinate_space="image_top_left",
                     page_width=image_width, page_height=image_height, page_unit="px", bbox_norm=box)
        x0,y0,x1,y1 = box
        mapped = [crop[0] + x0 * (crop[2]-crop[0]), crop[1] + y0 * (crop[3]-crop[1]),
                  crop[0] + x1 * (crop[2]-crop[0]), crop[1] + y1 * (crop[3]-crop[1])]
        return SourceRegion(
            source_sha256=document["source_sha256"], coordinate_space=target_coordinate_space,
            page_width=width, page_height=height,
            page_unit="pt" if target_coordinate_space == "cropbox_rotated_display" else "px",
            page_index=page_index if target_coordinate_space == "cropbox_rotated_display" else None,
            page_number=page_index+1 if target_coordinate_space == "cropbox_rotated_display" else None,
            bbox_norm=mapped, original_bbox=[x0*image_width,y0*image_height,x1*image_width,y1*image_height],
            transform={"source_image_width":image_width,"source_image_height":image_height,
                       "source_image_sha256":source_image_sha256,"source_region_bbox_norm":crop,
                       "mapping":"normalized_unmodified_crop_to_declared_source_display",
                       "rotation_already_backmapped_by_ocr":True},
        ).model_dump(exclude_none=True)
    return mapper


def adapt_ruled_grid(recovered: dict, document: dict, region_mapper: Callable, *,
                     ocr_result: dict, raw_ocr_ref: str | dict,
                     external_header_rows: list[list[dict]] | None = None,
                     notes: list[dict] | None = None, title: str = "") -> dict:
    """Create _span_table raw_rows only from one reliable, declared ruled crop.

    External headers/notes must quote explicit real source regions. They are
    context observations, never invented capacity/model column labels. Original
    OCR words and references remain separate from reviewed transcriptions.
    """
    result = {"status":"pending_no_table","raw_rows":[],"regions":[],"header_rows":0,
              "notes":[],"title":title,"cells":[],"issues":[],"adapter_version":VERSION,
              "review_status":"pending","facts_approved":False,"eligible_for_import":False}
    if recovered.get("status") != "structure_recovered_pending_review" or recovered.get("structural_issues") or not recovered.get("cells"):
        result["issues"] = ["ruled_grid_not_reliable"] + recovered.get("structural_issues",[])
        return result
    if ocr_result.get("status") != "recognized" or recovered.get("source_image_sha256") != ocr_result.get("source_sha256") or recovered.get("ocr_result_id") != ocr_result.get("result_id"):
        result["issues"] = ["ocr_grid_identity_mismatch"]
        return result
    result["ocr_metadata"] = {key:deepcopy(ocr_result.get(key)) for key in (
        "engine","engine_version","engine_model_version","engine_identity","config","config_sha256",
        "execution_identity_sha256","result_id","confidence","transform","source_sha256")}
    result["ocr_metadata"]["raw_ocr_ref"] = deepcopy(raw_ocr_ref)
    result["recovery_config"] = deepcopy(recovered.get("config"))

    def validated(regions):
        if not regions:
            raise ValueError("source locator required")
        output = [SourceRegion.model_validate(r).model_dump(exclude_none=True) for r in regions]
        if any(r["source_sha256"] != document["source_sha256"] for r in output):
            raise ValueError("context locator source mismatch")
        return output

    try:
        def word_key(word):
            return json.dumps([word.get("text_raw",word["text"]),word["bbox"],word["bbox_norm"]])

        observed = Counter(word_key(word) for word in ocr_result["words"])
        external = deepcopy(external_header_rows or [])
        for row in external:
            for cell in row:
                cell["source_regions"] = validated(cell.get("source_regions"))
                if "column_index" not in cell:
                    raise ValueError("external source header needs explicit column position")
                cell["is_header"] = True
                cell["review_status"] = "pending"
        raw_rows: list[list[dict]] = [[] for _ in range(recovered["grid_row_count"])]
        for cell in recovered["cells"]:
            actual = " ".join(w.get("text_raw",w["text"]) for w in cell["words"])
            if cell["text"] != actual or not cell["words"]:
                raise ValueError("cell text differs from actual OCR words")
            regions = validated([region_mapper(cell["bbox_norm"])])
            words = []
            for word in cell["words"]:
                key = word_key(word)
                if observed[key] <= 0:
                    raise ValueError("cell word not present in actual OCR observation")
                observed[key] -= 1
                mapped = validated([region_mapper(word["bbox_norm"])])
                words.append({**deepcopy(word),"source_regions":mapped})
            raw = {"text":actual,"column_index":cell["column_index"],"rowspan":cell["rowspan"],
                   "colspan":cell["colspan"],"is_header":cell["is_header"],"source_regions":regions,
                   "ocr_words":words,"ocr_image_bbox":deepcopy(cell["bbox"]),
                   "ocr_image_bbox_norm":deepcopy(cell["bbox_norm"]),"ocr_confidence":None,
                   "raw_ocr_ref":deepcopy(raw_ocr_ref),"review_status":"pending"}
            raw_rows[cell["row_index"]].append(raw)
        if any(observed.values()):
            raise ValueError("actual OCR words omitted from declared table crop")
        for row in raw_rows:
            row.sort(key=lambda cell:cell["column_index"])
        normalized_notes = deepcopy(notes or [])
        for note in normalized_notes:
            note["source_regions"] = validated(note.get("source_regions"))
            note["review_status"] = "pending"
        result.update(status="adapted_pending_review",raw_rows=external+raw_rows,
                      regions=validated([region_mapper(recovered["bbox_norm"])]),
                      header_rows=len(external)+recovered["header_rows"],notes=normalized_notes,
                      cells=[cell for row in raw_rows for cell in row],
                      issues=["ocr_content_review_required"])
    except (ValueError,KeyError,TypeError,IndexError) as error:
        result["issues"] = ["invalid_or_unverified_ocr_table_mapping",str(error)]
    return result


def build_ocr_table(recovered: dict, document: dict, region_mapper: Callable, *,
                    span_builder: Callable, **kwargs) -> dict:
    """Call an injected span builder and retain OCR metadata it does not handle."""
    adapted = adapt_ruled_grid(recovered,document,region_mapper,**kwargs)
    if adapted["status"] != "adapted_pending_review":
        return {"status":adapted["status"],"table":None,"adaptation":adapted}
    try:
        table = span_builder(adapted["raw_rows"],document,adapted["regions"],title=adapted["title"],
                             header_rows=adapted["header_rows"],notes=adapted["notes"])
    except ValueError as error:
        adapted.update(status="pending_no_table",raw_rows=[],issues=["span_builder_rejected_structure",str(error)])
        return {"status":adapted["status"],"table":None,"adaptation":adapted}
    original = {(row_index,cell.get("column_index",0)):cell
                for row_index,row in enumerate(adapted["raw_rows"]) for cell in row}
    for cell in table["cells"]:
        source = original.get((cell["row_index"],cell["column_index"]))
        if source is not None:
            for key in ("ocr_words","ocr_image_bbox","ocr_image_bbox_norm","ocr_confidence",
                        "raw_ocr_ref","extraction_method","text_raw","text_corrected",
                        "corrections","source_review_ref","transcription_review_status"):
                if key in source:
                    cell[key] = deepcopy(source[key])
            cell["review_status"] = "pending"
    table.update(extraction_method="ocr_ruled_grid",ocr_metadata=adapted["ocr_metadata"],
                 recovery_config=adapted["recovery_config"],adapter_version=VERSION,
                 review_status="pending",facts_approved=False,eligible_for_import=False)
    table["issues"] = sorted(set(table.get("issues",[])+adapted["issues"]))
    table["header_source"] = [region for row in adapted["raw_rows"][:adapted["header_rows"]]
                              for cell in row for region in cell["source_regions"]] or adapted["regions"]
    return {"status":"adapted_pending_review","table":table,"adaptation":adapted}
