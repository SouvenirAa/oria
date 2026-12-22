"""Reopen the exact archived source before accepting a K1 evidence reference."""

from __future__ import annotations

import uuid
from pathlib import Path

from .contracts import SourceRegion, canonical_json, chunk_linkage, file_sha256, source_path, text_sha256


def resolve_citation(root: Path, chunk: dict, document: dict, *, authorized: bool = True, for_online_use: bool = False) -> dict:
    """K1 location verification is distinct from fact approval or publication."""
    def rejected(reason: str) -> dict:
        return {"status": "rejected", "reason": reason, "chunk_id": chunk.get("chunk_id")}

    if not authorized:
        return rejected("unauthorized")
    if document.get("publication_state") in {"withdrawn", "revoked"} or document.get("review_status") in {"withdrawn", "revoked"}:
        return rejected("source_withdrawn")
    if for_online_use and not chunk.get("eligible_for_online", False):
        return rejected("not_published_or_approved")
    if not chunk.get("source_sha256") or not document.get("source_sha256"):
        return rejected("source_sha_missing")
    if chunk.get("document_id") != document.get("document_id") or chunk.get("document_version") != document.get("document_version"):
        return rejected("wrong_document_revision")
    if chunk["source_sha256"] != document["source_sha256"]:
        return rejected("source_sha_mismatch")
    if text_sha256(chunk.get("content", "")) != chunk.get("content_sha256"):
        return rejected("chunk_content_hash_mismatch")
    if text_sha256(chunk.get("embedding_text", "")) != chunk.get("embedding_text_sha256"):
        return rejected("embedding_text_hash_mismatch")
    payload = {k: chunk.get(k) for k in ("document_id", "document_version", "chunk_type", "content", "source_regions", "section_path", "chunker_version")}
    try:
        expected_id = str(uuid.uuid5(uuid.NAMESPACE_URL, canonical_json(("knowledge-chunk", payload))))
    except (TypeError, ValueError):
        return rejected("invalid_chunk_or_locator_values")
    if expected_id != chunk.get("chunk_id"):
        return rejected("chunk_identity_or_locator_changed")
    if text_sha256(canonical_json(chunk_linkage(chunk))) != chunk.get("linkage_sha256"):
        return rejected("chunk_evidence_linkage_changed")
    if chunk.get("chunk_type") == "figure_description" and chunk.get("caption_relation") == "wrong":
        return rejected("wrong_figure_caption")
    try:
        path = source_path(root, document["source_path"])
        if not path.is_file():
            return rejected("source_missing")
        if file_sha256(path) != document["source_sha256"]:
            return rejected("source_changed")
        if not chunk.get("source_regions"):
            return rejected("locator_missing")
        locations = []
        for item in chunk["source_regions"]:
            region = SourceRegion.model_validate(item)
            if region.source_sha256 != document["source_sha256"]:
                return rejected("region_source_sha_mismatch")
            if region.coordinate_space == "html_dom":
                from lxml import html
                tree = html.document_fromstring(path.read_bytes(), parser=html.HTMLParser(encoding=document.get("source_encoding", "utf-8"), no_network=True))
                nodes = tree.getroottree().xpath(region.xpath)
                if not nodes:
                    return rejected("html_anchor_missing")
                locations.append({"xpath": region.xpath, "source_excerpt": " ".join(" ".join(n.itertext()) for n in nodes)[:1200]})
            elif region.coordinate_space == "json_pointer":
                import json
                value = json.loads(path.read_text(encoding="utf-8-sig"))
                for token in region.json_pointer.strip("/").split("/") if region.json_pointer else []:
                    token = token.replace("~1", "/").replace("~0", "~")
                    value = value[int(token)] if isinstance(value, list) else value[token]
                locations.append({"json_pointer": region.json_pointer, "source_excerpt": str(value)[:1200]})
            elif region.coordinate_space == "cropbox_rotated_display":
                import pypdfium2 as pdfium
                pdf = pdfium.PdfDocument(str(path))
                try:
                    if region.page_index >= len(pdf):
                        return rejected("pdf_page_missing")
                    page = pdf[region.page_index]
                    width, height = page.get_size()
                    if abs(width - region.page_width) > 0.1 or abs(height - region.page_height) > 0.1:
                        return rejected("pdf_display_dimensions_mismatch")
                    locations.append({"page_number": region.page_number, "bbox_norm": region.bbox_norm, "page_width": width, "page_height": height, "coordinate_space": region.coordinate_space})
                finally:
                    pdf.close()
            elif region.coordinate_space == "image_top_left":
                from PIL import Image
                with Image.open(path) as image:
                    image.verify()
                with Image.open(path) as image:
                    if image.size != (region.page_width, region.page_height):
                        return rejected("image_dimensions_mismatch")
                locations.append({"bbox_norm": region.bbox_norm, "coordinate_space": region.coordinate_space})
    except (OSError, ValueError, KeyError, IndexError) as exc:
        return rejected("invalid_source_or_locator:" + type(exc).__name__)
    return {"status": "located", "chunk_id": chunk["chunk_id"], "document_id": document["document_id"], "document_version": document["document_version"], "source_sha256": document["source_sha256"], "source_path": document["source_path"], "source_url": document["source_url"], "locations": locations, "semantic_support_verified": False, "facts_approved": False, "online_use": False}
