"""Evidence-bound figure triage and source-scoped visual explanations for K4.

No database, network, OCR or model calls. Repeated streams are references,
never proof that surrounding technical conditions or visual semantics agree.
"""
from collections import Counter, defaultdict
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import time

from .contracts import SourceRegion, canonical_json, file_sha256, identity, text_sha256

VERSION = "oria.knowledge.k4.figures.review:v1"
K3 = "data/knowledge/batches/k3-cleaning-matching-20261025/prepared"
FLAGS = {"facts_approved": False, "eligible_for_import": False,
         "eligible_for_online": False, "eligible_for_rule_use": False}


def rows(path):
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def save_rows(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for value in values:
            stream.write(canonical_json(value) + "\n")


def validate_description(description, root=None):
    if (description.get("review_status") != "source_visual_reviewed"
            or description.get("visual_relationship_reviewed") is not True
            or description.get("key_conditions_and_numeric_labels_checked") is not True):
        raise ValueError("Unreviewed visual relationship cannot enter explanation candidates")
    if any(description.get(key) is not False for key in FLAGS) or description.get("exact_rule_use") is not False:
        raise ValueError("Figure explanation is not a rule or publication approval")
    if text_sha256(description.get("content", "")) != description.get("content_sha256"):
        raise ValueError("Reviewed description content changed")
    if not description.get("visual_evidence") or not description.get("source_regions"):
        raise ValueError("Missing actual visual evidence or source locator")
    if description.get("source_scope", {}).get("source_sha256") != description["source_sha256"]:
        raise ValueError("Figure description lacks exact source scope")
    for region in description["source_regions"]:
        SourceRegion.model_validate(region)
        if region["source_sha256"] != description["source_sha256"]:
            raise ValueError("Description uses a different original source")
    for evidence in description["visual_evidence"]:
        if evidence.get("actual_image_opened") is not True:
            raise ValueError("Rendered file existence does not prove visual inspection")
        if root is not None:
            path = (Path(root) / evidence["path"]).resolve()
            if not path.is_relative_to(Path(root).resolve()) or file_sha256(path) != evidence["sha256"]:
                raise ValueError("Visual evidence missing, outside project, or changed")


def add_visual_pixel_proofs(root, documents, figures, proofs, roles):
    """Masks/transforms can differ despite identical image streams; hash RGBA."""
    import pypdfium2 as pdfium
    figures_by_id = {figure["figure_id"]: figure for figure in figures}
    selected = defaultdict(lambda: defaultdict(list))
    for proof in proofs:
        if proof["asset_signature"] in roles and not proof.get("rendered_pixels_sha256"):
            selected[proof["source_sha256"]][proof["source_regions"][0]["page_index"]].append(proof)
    by_sha = {document["source_sha256"]: document for document in documents.values()}
    for source_sha, pages in selected.items():
        path = Path(root) / by_sha[source_sha]["source_path"]
        if file_sha256(path) != source_sha:
            raise ValueError("Original PDF changed before visual-role reuse")
        with pdfium.PdfDocument(str(path)) as pdf:
            for page_index, on_page in pages.items():
                page = pdf[page_index]
                try:
                    objects = list(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]))
                    for proof in on_page:
                        index = figures_by_id[proof["figure_id"]]["source_image_index"]
                        bitmap = objects[index].get_bitmap(render=True)
                        image = bitmap.to_pil().convert("RGBA").copy()
                        proof["rendered_pixels_sha256"] = hashlib.sha256(image.tobytes()).hexdigest()
                        proof["rendered_size"] = list(image.size)
                        proof["rendered_pixels_method"] = "original PdfImage.get_bitmap(render=True), complete RGBA pixel hash"
                finally:
                    page.close()
    return proofs


def dom_figure_proof(root, figure, document, cache):
    """Use the actual archived image node, not a filename-only role guess."""
    from lxml import html
    regions = figure.get("source_regions", [])
    if not regions:
        return None
    region = regions[0]
    source_sha = document["source_sha256"]
    if source_sha not in cache:
        path = Path(root) / document["source_path"]
        if file_sha256(path) != source_sha:
            raise ValueError("Original HTML/JSON bytes changed")
        raw = path.read_bytes()
        if document["format"] == "rendered_dom_json":
            value = json.loads(raw.decode("utf-8-sig"))
            for piece in region.get("json_pointer", "").split("/")[1:]:
                key = piece.replace("~1", "/").replace("~0", "~")
                value = value[int(key)] if isinstance(value, list) else value[key]
            raw = value.encode("utf-8")
        elif raw.startswith(b"\x1f\x8b\x08"):
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise ValueError("Archived HTML exceeds frozen decoding limit")
        cache[source_sha] = html.document_fromstring(raw, parser=html.HTMLParser(encoding="utf-8", no_network=True)).getroottree()
    tree = cache[source_sha]
    xpath = region.get("xpath") or region.get("transform", {}).get("embedded_html_xpath")
    if not xpath:
        return None
    nodes = tree.xpath(xpath)
    if len(nodes) != 1 or str(nodes[0].tag).lower() != "img":
        return {"source_sha256": source_sha, "xpath": xpath, "status": "original_image_node_unconfirmed"}
    node = nodes[0]
    attrs = {key: node.get(key) for key in ("src", "alt", "class", "id", "role") if node.get(key) is not None}
    evidence = {"source_sha256": source_sha, "xpath": xpath, "status": "original_image_node_confirmed",
                "image_attributes": attrs}
    for ancestor in [node, *node.iterancestors()]:
        tag, role = str(ancestor.tag).lower(), ancestor.get("role")
        classes = set(ancestor.get("class", "").lower().split())
        # Some server-rendered sites wrap their entire article in a form.
        # Such a wrapper is not evidence that the technical figure is UI.
        ui_form = tag == "form" and (re.search(r"(?i)mail|search|newsletter|subscribe|register|login", ancestor.get("id", "") + " " + ancestor.get("class", ""))
                                     or not ancestor.xpath(".//article|.//main"))
        if tag in {"nav", "footer", "button"} or ui_form or role in {"navigation", "dialog", "menu", "banner"} or classes.intersection({"modal-mask", "modal-email", "modal-body"}):
            return {**evidence, "role": "interface_asset", "ancestor_xpath": tree.getpath(ancestor),
                    "ancestor_tag": tag, "ancestor_role": role, "ancestor_class": ancestor.get("class")}
    # Logo roles require agreement between explicit node metadata and the
    # archived image URL/class. A small technical connector is not decoration.
    label = (node.get("alt", "") + " " + node.get("class", "") + " " + node.get("id", "")).lower()
    image_url = (node.get("src", "") or figure.get("asset_source_url") or "").lower()
    if re.search(r"\blogo\b|ロゴ|商标|品牌标志", label) and re.search(r"logo", image_url + " " + node.get("class", "").lower()):
        return {**evidence, "role": "declared_brand_logo"}
    return {**evidence, "role": "unclassified_content_image"}


def triage_figure(figure, document, asset_proof=None, dom_proof=None,
                  reviewed_descriptions=(), source_controls=(), known_asset_roles=None):
    for key in ("source_sha256", "document_id", "document_version"):
        if figure.get(key) != document.get(key):
            raise ValueError("Figure/document identity mismatch")
    for region in figure.get("source_regions", []):
        if region.get("source_sha256") != document["source_sha256"]:
            raise ValueError("Cross-source figure locator")
    record = {key: document[key] for key in ("source_sha256", "document_id", "document_version")}
    record.update(figure_id=figure["figure_id"], source_regions=figure.get("source_regions", []),
                  review_id=identity("k4-figure-review", VERSION, figure["figure_id"]), review_version=VERSION,
                  eligible_for_explanation=False, exact_rule_use=False, **FLAGS)
    exclusion = next((c for c in source_controls if c.get("source_sha256") == document["source_sha256"]
                      and c.get("decision") == "exclude_entire_source_from_K4_content"), None)
    if exclusion:
        return {**record, "decision": "excluded_source_scope", "reason_codes": ["source_content_control_excluded"], "proof": exclusion}
    if not record["source_regions"]:
        return {**record, "decision": "quarantined", "reason_codes": ["figure_locator_missing"]}
    if dom_proof and dom_proof.get("source_sha256") != document["source_sha256"]:
        raise ValueError("DOM role proof source mismatch")
    if dom_proof and dom_proof.get("role") in {"interface_asset", "declared_brand_logo"}:
        return {**record, "decision": "non_knowledge_asset", "reason_codes": [dom_proof["role"]], "proof": dom_proof}
    references = [d for d in reviewed_descriptions if figure["figure_id"] in d.get("original_figure_ids", [])
                  and d.get("source_sha256") == document["source_sha256"]]
    if references:
        for description in references:
            validate_description(description)
        return {**record, "decision": "reviewed_in_source_context", "reason_codes": ["complete_page_visual_review_with_scope"],
                "description_ids": [d["description_id"] for d in references], "eligible_for_explanation": True,
                "review_status": "source_visual_reviewed_not_rule_approval"}
    if asset_proof and asset_proof.get("source_sha256") != document["source_sha256"]:
        raise ValueError("Embedded asset proof source mismatch")
    role = (known_asset_roles or {}).get(asset_proof.get("asset_signature")) if asset_proof else None
    if (role and role.get("source_sha256") == document["source_sha256"]
            and role.get("decision") == "non_knowledge_asset"
            and role.get("review_status") == "visually_reviewed_asset_role"
            and role.get("visual_evidence")
            and asset_proof.get("rendered_pixels_sha256")
            and asset_proof["rendered_pixels_sha256"] == role.get("rendered_pixels_sha256")
            and asset_proof.get("rendered_size") == role.get("rendered_size")):
        return {**record, "decision": "non_knowledge_asset", "reason_codes": ["same_source_stream_of_visually_reviewed_decoration"],
                "proof": asset_proof, "canonical_review": role}
    if asset_proof and asset_proof.get("canonical_figure_id") != figure["figure_id"]:
        return {**record, "decision": "repeated_asset_context_pending", "reason_codes": ["same_source_embedded_stream_reused_semantics_not_inferred"], "proof": asset_proof}
    if figure.get("asset_status") == "not_archived" and not figure.get("archived_assets"):
        return {**record, "decision": "missing_external_asset", "reason_codes": ["original_image_bytes_not_archived"], "proof": dom_proof}
    if document["format"] == "pdf":
        area = max(((r.get("bbox_norm", [0, 0, 0, 0])[2] - r.get("bbox_norm", [0, 0, 0, 0])[0]) *
                    (r.get("bbox_norm", [0, 0, 0, 0])[3] - r.get("bbox_norm", [0, 0, 0, 0])[1]) for r in record["source_regions"]), default=0)
        category = "page_raster_context_pending" if area >= .8 else "embedded_content_pending"
        return {**record, "decision": category, "reason_codes": ["technical_or_illustrative_content_requires_visual_scope_review"], "proof": asset_proof}
    return {**record, "decision": "content_image_pending", "reason_codes": ["caption_or_visual_relationship_not_confirmed"], "proof": dom_proof}


def build_pdf_asset_proofs(root, documents, figures):
    import pypdfium2 as pdfium
    selected = defaultdict(lambda: defaultdict(list))
    for figure in figures:
        if documents[figure["document_id"]]["format"] == "pdf":
            selected[figure["document_id"]][figure["source_regions"][0]["page_index"]].append(figure)
    proofs, failures, canonicals = [], [], {}
    for document_id, pages in selected.items():
        document = documents[document_id]
        path = Path(root) / document["source_path"]
        if file_sha256(path) != document["source_sha256"]:
            raise ValueError("Original PDF changed")
        with pdfium.PdfDocument(str(path)) as pdf:
            for page_index, on_page in pages.items():
                page = pdf[page_index]
                width, height = page.get_size()
                try:
                    objects = list(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]))
                    for figure in on_page:
                        index = figure.get("source_image_index")
                        expected = figure["source_regions"][0]["bbox_norm"]
                        candidates = [objects[index]] if isinstance(index, int) and index < len(objects) else objects
                        match = None
                        for obj in candidates:
                            left, bottom, right, top = obj.get_bounds()
                            box = [left / width, 1 - top / height, right / width, 1 - bottom / height]
                            if max(abs(a - b) for a, b in zip(box, expected)) < .002:
                                match = obj
                                break
                        if match is None:
                            failures.append({"figure_id": figure["figure_id"], "source_sha256": document["source_sha256"],
                                             "reason": "pdfium_image_bounds_not_matched_no_duplicate_inference"})
                            continue
                        metadata = match.get_metadata()
                        stream_sha = hashlib.sha256(bytes(match.get_data())).hexdigest()
                        signature = identity("same-source-pdf-image-stream", document["source_sha256"], stream_sha,
                                             metadata.width, metadata.height, metadata.bits_per_pixel,
                                             metadata.colorspace, match.get_filters())
                        canonical = canonicals.setdefault(signature, figure["figure_id"])
                        proofs.append({"figure_id": figure["figure_id"], "source_sha256": document["source_sha256"],
                                       "asset_signature": signature, "stream_sha256": stream_sha,
                                       "pixel_width": metadata.width, "pixel_height": metadata.height,
                                       "bits_per_pixel": metadata.bits_per_pixel, "colorspace": metadata.colorspace,
                                       "filters": match.get_filters(), "canonical_figure_id": canonical,
                                       "source_regions": figure["source_regions"],
                                       "proof_method": "same_source_original_image_stream_and_verified_page_bounds",
                                       "does_not_prove_equal_surrounding_semantics": True})
                finally:
                    page.close()
    return proofs, failures


def process_corpus(root, batch):
    root, batch = Path(root).resolve(), Path(batch).resolve()
    started = time.perf_counter()
    output = batch / "review/figures"
    documents = {d["document_id"]: d for d in rows(root / K3 / "documents.jsonl")}
    figures = list(rows(root / K3 / "figures.jsonl"))
    checked_sources = {figure["document_id"] for figure in figures}
    for document_id in checked_sources:
        document = documents[document_id]
        if file_sha256(root / document["source_path"]) != document["source_sha256"]:
            raise ValueError("Original source changed before figure review")
    controls = list(rows(root / K3 / "source-content-controls.jsonl"))
    descriptions = list(rows(output / "reviewed-descriptions.jsonl")) if (output / "reviewed-descriptions.jsonl").exists() else []
    for description in descriptions:
        validate_description(description, root)
    asset_path = output / "embedded-asset-proofs.jsonl"
    if asset_path.exists():
        proofs = list(rows(asset_path))
        asset_cache = True
    else:
        proofs, failures = build_pdf_asset_proofs(root, documents, figures)
        save_rows(asset_path, proofs)
        save_rows(output / "asset-proof-unmatched.jsonl", failures)
        asset_cache = False
    known_path = output / "reviewed-asset-roles.jsonl"
    known = {p["asset_signature"]: p for p in rows(known_path)} if known_path.exists() else {}
    for role in known.values():
        if file_sha256(root / role["visual_evidence"]["path"]) != role["visual_evidence"]["sha256"]:
            raise ValueError("Reviewed asset-role bitmap changed")
    proofs = add_visual_pixel_proofs(root, documents, figures, proofs, known)
    save_rows(asset_path, proofs)
    proof_by_id = {p["figure_id"]: p for p in proofs}
    cache, reviews = {}, []
    for figure in figures:
        document = documents[figure["document_id"]]
        dom = dom_figure_proof(root, figure, document, cache) if document["format"] in {"html", "rendered_dom_json"} else None
        reviews.append(triage_figure(figure, document, proof_by_id.get(figure["figure_id"]), dom,
                                     descriptions, controls, known))
    save_rows(output / "figure-reviews.jsonl", reviews)
    summary = {"figure_count": len(figures), "review_count": len(reviews),
               "decisions": dict(Counter(r["decision"] for r in reviews)),
               "embedded_stream_proofs": len(proofs), "asset_proof_cache_reused": asset_cache,
               "reviewed_descriptions": len(descriptions), "review_seconds": time.perf_counter() - started,
               "formal_fact_approvals": 0, "original_sources_sha_checked": len(checked_sources),
               "input_sources_read_only": True,
               "limits": "All figures triaged; only explicitly recorded pages/assets visually reviewed. Repeated streams do not establish context equivalence."}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True)
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[3]
    print(json.dumps(process_corpus(project, project / args.batch), ensure_ascii=False, indent=2))
