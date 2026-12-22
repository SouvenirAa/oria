"""K3 source cleaning and layout extraction; no facts, chunks, network or OCR calls."""
from __future__ import annotations

from collections import Counter
from bisect import bisect_left
from pathlib import Path
import json
import re
import time
from typing import Any

from .contracts import SourceRegion, canonical_json, clean_text, file_sha256, identity, language_of, source_path, text_sha256
from .extractors import _element, _span_table, extract_html, pdf_region

PARSER_VERSION = "oria.knowledge.k3.native.v1.1"
ARTICLE_KEYS = {"articlebody", "body", "bodytext", "text", "markdown", "content", "visible_text", "extracted_text"}
RECORD_FIELD = re.compile(r"cpu|processor|partno|bios|memory|dimm|frequency|model|download_version|ramspeed|socket|releasedate|downloadurl|filename|^version$", re.I)
ERROR_TITLE = re.compile(r"just a moment|access denied|request rejected|attention required|404|page not found|technical difficulties", re.I)


def _pointer(parent: str, token: Any) -> str:
    return parent + "/" + str(token).replace("~", "~0").replace("/", "~1")


def _walk(value: Any, pointer: str = ""):
    yield pointer, value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _walk(child, _pointer(pointer, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk(child, _pointer(pointer, index))


def _document(task: dict) -> dict:
    sha = task["source_sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("Invalid source SHA")
    version = task.get("document_version", "sha256:" + sha)
    if version != "sha256:" + sha:
        raise ValueError("Document version must be actual byte SHA")
    return {"document_id": task.get("document_id") or identity("document", task.get("source_url") or task["source_path"]),
            "document_version": version, "source_sha256": sha, "source_path": task["source_path"],
            "source_url": task.get("source_url"), "title": task.get("title", ""),
            "format": task["format"], "parser_version": PARSER_VERSION,
            "source_version_label": task.get("source_version_label"),
            "catalog_metadata": task.get("catalog_metadata", {}),
            "review_status": "pending", "facts_approved": False, "eligible_for_import": False}


def _css_path(node: Any) -> str:
    parts = []
    for item in [*reversed(list(node.iterancestors())), node]:
        if not isinstance(item.tag, str):
            continue
        siblings = [c for c in item.getparent()] if item.getparent() is not None else [item]
        same = [c for c in siblings if c.tag == item.tag]
        parts.append(item.tag + f":nth-of-type({same.index(item) + 1})")
    return " > ".join(parts)


def _html_profile(path: Path, profile: dict) -> tuple[dict, dict]:
    """Select a real DOM node without mutating the source tree or inventing locators."""
    from lxml import html
    raw = path.read_bytes()
    try:
        raw.decode("utf-8-sig")
        encoding = "utf-8"
    except UnicodeDecodeError:
        encoding = profile.get("encoding")
    tree = html.document_fromstring(raw, parser=html.HTMLParser(no_network=True, recover=True, encoding=encoding))
    candidates = tree.cssselect(profile["body_selector"]) if profile.get("body_selector") else tree.xpath(
        "//article|//main|//*[@role='main']|//*[contains(@class,'article-content') or contains(@class,'article__body') or contains(@id,'articleContent')]"
    )
    explicit = bool(candidates)
    if not candidates:
        candidates = tree.xpath("//body") or [tree]
    def values(node):
        excluded = set(node.xpath(".//script|.//style|.//nav|.//footer|.//noscript|.//template|.//*[@role='navigation']"))
        strings = [str(v) for v in node.xpath(".//text()") if not any(a in excluded for a in [v.getparent(), *v.getparent().iterancestors()])]
        text = clean_text(" ".join(strings))
        links = clean_text(" ".join(node.xpath(".//a//text()")))
        paragraph_chars = sum(len(clean_text(" ".join(p.itertext()))) for p in node.xpath(".//p"))
        return text, len(links)/max(1, len(text)), paragraph_chars, len(node.xpath(".//td|.//th"))
    body = max(candidates, key=lambda n: len(values(n)[0]) * (1 - min(.9, values(n)[1])) + values(n)[2] * .5)
    text, link_ratio, paragraphs, cells = values(body)
    substantive = (len(text) >= 220 and link_ratio < .65 and (paragraphs >= 100 or len(text) >= 600)) or cells >= 6
    status = "body_available" if substantive else "no_body" if len(text) < 100 or link_ratio > .75 else "body_needs_review"
    title = clean_text(" ".join(tree.xpath("//title/text()")))
    if ERROR_TITLE.search(title) and len(text) < 1000:
        status = "no_body"
    detected_encoding = tree.getroottree().docinfo.encoding
    selected = {**profile, "encoding": encoding or profile.get("encoding") or detected_encoding, "body_selector": _css_path(body)}
    selected["scope_exclusions"] = [*profile.get("scope_exclusions", []),
        {"selector": "[role='navigation']", "reason": "navigation_chrome"},
        {"selector": ".gbt-ds-header-sticky", "reason": "sticky_header_presentation_duplicate"},
        {"selector": "table[role='presentation']", "reason": "presentation_table_requires_original_table"}]
    table_headers={}
    for table in body.xpath(".//table"):
        head=table.xpath("./thead/tr")
        count=len(head)
        if not head:
            for row in table.xpath("./tr|./thead/tr|./tbody/tr|./tfoot/tr"):
                if row.xpath("./th") and not row.xpath("./td"):
                    count+=1
                else:
                    break
        table_headers[table.getroottree().getpath(table)]={"header_rows":count,"basis":"explicit_thead" if head else "leading_TH_rows" if count else "unknown_all_rows_preserved"}
    return selected, {"selected_body_xpath": body.getroottree().getpath(body), "selection_method": "source_profile" if profile.get("body_selector") else "scored_semantic_body" if explicit else "body_fallback",
                      "body_characters": len(text), "link_text_ratio": round(link_ratio, 4), "body_status": status,
                      "body_selection_review_status": "pending", "title": title,
                      "source_encoding": selected["encoding"], "title_xpaths":[tree.getroottree().getpath(n) for n in tree.xpath("//title")],
                      "table_header_evidence":table_headers,
                      "primary_heading_xpaths":[tree.getroottree().getpath(n) for n in body.xpath(".//h1")],
                      "primary_heading_texts":[clean_text(" ".join(n.itertext())) for n in body.xpath(".//h1")]}


def _html(path: Path, document: dict, profile: dict) -> dict:
    selected, selection = _html_profile(path, profile)
    result = extract_html(path, document, selected)
    if selection["body_status"] == "no_body":
        result.update(status="no_body", elements=[], tables=[], figures=[])
        result["issues"] = sorted(set(result.get("issues", []) + ["no_verified_substantive_body"]))
    elif selection["body_status"] == "body_needs_review":
        result["status"] = "partial"
        result["issues"] = sorted(set(result.get("issues", []) + ["body_selection_needs_review"]))
    for table in result["tables"]:
        table_xpath=table["source_regions"][0]["xpath"]
        header_evidence=selection["table_header_evidence"][table_xpath]
        desired_headers=profile.get("header_rows",header_evidence["header_rows"])
        if type(desired_headers) is not int or desired_headers<0:
            raise ValueError("Invalid declared HTML table header count")
        if table["header_rows"]!=desired_headers:
            physical_rows=[[] for _ in range(max(c["row_index"] for c in table["cells"])+1)]
            for cell in table["cells"]:
                physical_rows[cell["row_index"]].append(dict(cell))
            replacement=_span_table(physical_rows,document,table["source_regions"],title=table["title"],header_rows=desired_headers,notes=table["notes"])
            table.update(replacement)
        table["header_role"]="source_profile" if "header_rows" in profile else header_evidence["basis"]
        if desired_headers==0:
            table["issues"]=sorted(set(table["issues"])|{"table_header_role_unconfirmed"})
        table["table_schema_version"] = PARSER_VERSION
        table["subject_scope_review_status"] = "pending"
        table["document_scope_inheritance_allowed"] = False
        table_xpath = table["source_regions"][0]["xpath"]
        for note in table["notes"]:
            inside = all(r["xpath"].startswith(table_xpath + "/") for r in note["source_regions"])
            note["scope_review_status"] = "pending"
            if not inside:
                note["applies_to"] = "table_context_unverified"
        known = {n["note_id"] for n in table["notes"] if n["applies_to"] == "table"}
        context = [n["note_id"] for n in table["notes"] if n["note_id"] not in known]
        for row in table["rows"]:
            row["note_ids"] = [i for i in row["note_ids"] if i in known]
            row["context_note_ids"] = context
    result["body_selection"] = selection
    result["subject_evidence"] = [{"text":selection["title"],"role":"document_title","source_regions":[{"source_sha256":document["source_sha256"],"coordinate_space":"html_dom","xpath":xpath}],"review_status":"pending"} for xpath in selection["title_xpaths"] if selection["title"]]
    result["subject_evidence"] += [{"text":text,"role":"primary_heading","source_regions":[{"source_sha256":document["source_sha256"],"coordinate_space":"html_dom","xpath":xpath}],"review_status":"pending"} for xpath,text in zip(selection["primary_heading_xpaths"],selection["primary_heading_texts"]) if text]
    return result


def _embedded_regions(value: Any, pointer: str, html_sha: str, source_sha: str) -> Any:
    if isinstance(value, list):
        return [_embedded_regions(v, pointer, html_sha, source_sha) for v in value]
    if isinstance(value, dict):
        if value.get("coordinate_space") == "html_dom":
            return SourceRegion(source_sha256=source_sha, coordinate_space="json_pointer", json_pointer=pointer,
                transform={"embedded_html_xpath": value["xpath"], "embedded_html_sha256": html_sha,
                           "representation": "archived_JSON_embedded_HTML"}).model_dump(exclude_none=True)
        return {k:_embedded_regions(v, pointer, html_sha, source_sha) for k,v in value.items()}
    return value


def _json(path: Path, document: dict, profile: dict, artifacts: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    for pointer, value in _walk(data):
        if isinstance(value, str) and pointer.rsplit("/",1)[-1] in {"rendered_html", "html", "outerHTML", "dom_html", "full_html"} and "<" in value:
            artifacts.mkdir(parents=True, exist_ok=True)
            target = artifacts/(document["source_sha256"] + "-embedded.html")
            raw = value.encode("utf-8")
            if target.exists() and target.read_bytes() != raw:
                raise ValueError("Embedded HTML artifact conflict")
            target.write_bytes(raw)
            result = _html(target, document, profile)
            result = _embedded_regions(result, pointer, text_sha256(value), document["source_sha256"])
            result["representation"] = "archived_JSON_embedded_HTML"
            result["embedded_html"] = {"json_pointer":pointer, "sha256":text_sha256(value), "artifact_name":target.name}
            result["source_query_context"] = {k:v for k,v in data.items() if k not in {"rendered_html", "html", "outerHTML", "dom_html", "full_html"}} if isinstance(data,dict) else {}
            result["subject_evidence"] += _json_subject_evidence(data,document)
            return result
    tables, elements, issues = [], [], []
    counts = []
    for pointer, value in _walk(data):
        if pointer.rsplit("/",1)[-1].lower() in {"count","total","totalcount","records_total","totalrecords"}:
            try:
                counts.append({"json_pointer":pointer,"declared_total":int(value)})
            except (ValueError,TypeError):
                pass
        if isinstance(value, list) and value and all(isinstance(x,dict) for x in value):
            columns = list(dict.fromkeys(k for row in value for k in row))
            if not any(RECORD_FIELD.search(k) and any(k in row and not isinstance(row[k],(dict,list)) for row in value) for k in columns):
                continue
            region = {"source_sha256":document["source_sha256"],"coordinate_space":"json_pointer","json_pointer":pointer}
            cells = [[{"text":key,"is_header":True,"source_regions":[{**region,"transform":{"JSON_object_field_name":key}}]} for key in columns]]
            original_rows = []
            for ri, row in enumerate(value):
                items = []
                for key in columns:
                    present = key in row
                    original = row.get(key)
                    # Missing and explicit null remain distinct. A missing field points to its row.
                    field_region = {**region,"json_pointer":_pointer(_pointer(pointer,ri),key) if present else _pointer(pointer,ri)}
                    field_region["transform"] = {"JSON_field_present":present,"JSON_field_name":key}
                    txt = original if isinstance(original,str) else canonical_json(original) if present else ""
                    items.append({"text":txt,"original_value":original,"source_regions":[field_region]})
                cells.append(items)
                original_rows.append(row)
            table = _span_table(cells,document,[region],title=profile.get("table_title", "Structured source records"),header_rows=1)
            table.update(table_schema_version=PARSER_VERSION, extraction_method="structured_JSON_records", original_rows=original_rows,
                         subject_scope_review_status="pending", document_scope_inheritance_allowed=False,
                         header_role="JSON_field_names_not_visual_table_headers", scope_status="source_query_scope_unverified",
                         source_record_array_pointer=pointer)
            tables.append(table)
        elif isinstance(value,str) and pointer.rsplit("/",1)[-1].lower() in ARTICLE_KEYS and len(value.strip()) >= 80:
            region={"source_sha256":document["source_sha256"],"coordinate_space":"json_pointer","json_pointer":pointer}
            elements.append(_element(document,"paragraph",value,[region],extraction_method="archived_JSON_text",issues=["extracted_text_provenance_review_required"]))
    if isinstance(data,dict) and isinstance(data.get("contents"),list) and data["contents"] and not tables:
        for index, value in enumerate(data["contents"]):
            region={"source_sha256":document["source_sha256"],"coordinate_space":"json_pointer","json_pointer":f"/contents/{index}"}
            elements.append(_element(document,"source_value",value if isinstance(value,str) else canonical_json(value),[region],original_value=value,issues=["flat_support_field_layout_unconfirmed"]))
        issues.append("flat_support_field_layout_unconfirmed")
    contexts=_json_context_elements(data,document,[t["source_record_array_pointer"] for t in tables])
    elements.extend(contexts)
    if contexts:
        issues.append("source_context_scope_unverified")
    if counts and tables and any(c["declared_total"] > max(t["row_count"] for t in tables) for c in counts):
        issues.append("source_pagination_incomplete_observed")
    if any(e.get("extraction_method")=="archived_JSON_text" for e in elements):
        issues.append("extracted_text_provenance_review_required")
    status = "partial" if elements else "usable" if tables else "no_body"
    if not elements and not tables:
        issues.append("no_substantive_JSON_body")
    return {"pages":[],"elements":elements,"tables":tables,"figures":[],"issues":issues,"status":status,"subject_evidence":_json_subject_evidence(data,document),
            "declared_counts":counts,"source_query_context":{k:v for k,v in data.items() if not isinstance(v,(dict,list))} if isinstance(data,dict) else {}}


def _json_context_elements(data: Any, document: dict, record_pointers: list[str]) -> list[dict]:
    """Keep source-wide restrictions without claiming that they apply to every row."""
    keys={"note","notes","remark","remarks","warning","warnings","disclaimer","condition","conditions","footnote","footnotes"}
    result=[]
    seen=set()
    for pointer,value in _walk(data):
        if pointer.rsplit("/",1)[-1].casefold() not in keys or any(pointer.startswith(p+"/") for p in record_pointers):
            continue
        for child,text in _walk(value,pointer):
            if child in seen or not isinstance(text,str) or not text.strip():
                continue
            seen.add(child)
            region={"source_sha256":document["source_sha256"],"coordinate_space":"json_pointer","json_pointer":child}
            result.append(_element(document,"source_context",text,[region],extraction_method="native_JSON_source_context",
                text_raw=text,scope_review_status="pending",applies_to="source_context_unverified",
                issues=["source_context_scope_unverified"]))
    return result


def _json_subject_evidence(data: Any, document: dict) -> list[dict]:
    result=[]
    if not isinstance(data,dict):
        return result
    for key in ["board_title","product_model","model","product_name","ProductName","title","headline"]:
        value=data.get(key)
        if isinstance(value,str) and value.strip():
            result.append({"text":clean_text(value),"role":"captured_subject_context" if key=="board_title" else "declared_document_subject_candidate",
                "source_regions":[{"source_sha256":document["source_sha256"],"coordinate_space":"json_pointer","json_pointer":_pointer("",key)}],"review_status":"pending"})
    return result


def _native_pdf_table(table: Any, page: Any, document: dict, header_rows: int, chars: list[dict], centers: list[float], char_order: dict | None = None) -> dict:
    """K1 geometry semantics with a per-page vertical index, rather than cell × page scans."""
    from pdfplumber.utils import extract_text
    xs=sorted({round(v,3) for box in table.cells for v in (box[0],box[2])})
    ys=sorted({round(v,3) for box in table.cells for v in (box[1],box[3])})
    rows=[[] for _ in ys[:-1]]
    if char_order is None:
        char_order={id(ch):index for index,ch in enumerate(page.chars)}
    for box in sorted(table.cells,key=lambda b:(b[1],b[0])):
        ci,ce=xs.index(round(box[0],3)),xs.index(round(box[2],3))
        ri,re_=ys.index(round(box[1],3)),ys.index(round(box[3],3))
        selected=[ch for ch in chars[bisect_left(centers,box[1]):bisect_left(centers,box[3])] if box[0] <= (ch["x0"]+ch["x1"])/2 < box[2]]
        selected.sort(key=lambda ch:char_order[id(ch)])
        rows[ri].append({"text":extract_text(selected,layout=False) or "","column_index":ci,"colspan":ce-ci,"rowspan":re_-ri,
                         "source_regions":[pdf_region(page,box,document["source_sha256"])]})
    return _span_table(rows,document,[pdf_region(page,table.bbox,document["source_sha256"])],header_rows=header_rows)


def _pdf(path: Path, document: dict, profile: dict) -> dict:
    import pdfplumber
    elements, tables, figures, pages, queue, issues = [], [], [], [], [], []
    sha = document["source_sha256"]
    with pdfplumber.open(path) as pdf:
        total = len(pdf.pages)
        selected = profile.get("pages") or list(range(1,total+1))
        if any(type(i) is not int or not 1 <= i <= total for i in selected):
            raise ValueError("Selected PDF page outside source")
        for number in selected:
            source = pdf.pages[number-1]
            try:
                page = source.crop(source.cropbox,strict=False)
                page.rotation = source.rotation
                text = page.extract_text(layout=False) or ""
                bad = "(cid:" in text or text.count("\ufffd") > 3
                words = page.extract_words()
                indexed_chars=sorted(source.chars,key=lambda c:(c["top"]+c["bottom"])/2)
                centers=[(c["top"]+c["bottom"])/2 for c in indexed_chars]
                char_order={id(ch):index for index,ch in enumerate(source.chars)}
                skipped = []
                page_tables = []
                try:
                    detected = page.find_tables(profile.get("table_settings",{}))
                    for index, detected_table in enumerate(detected):
                        if len(detected_table.rows) < 2:
                            continue
                        table = _native_pdf_table(detected_table,source,document,profile.get("header_rows",0),indexed_chars,centers,char_order)
                        table.update(table_schema_version=PARSER_VERSION,source_table_index=index,physical_page=number,
                            extraction_method="native_PDF_geometry",subject_scope_review_status="pending",
                            document_scope_inheritance_allowed=False, header_role="source_profile" if "header_rows" in profile else "unconfirmed_all_rows_preserved")
                        page_tables.append(table)
                        skipped.append(detected_table.bbox)
                except (ValueError,IndexError,TypeError) as error:
                    issues.append(f"page_{number}:table_structure_error:{type(error).__name__}")
                lines = {}
                for word in words:
                    if any(x0 <= word["x0"] and word["x1"] <= x1 and top <= word["top"] and word["bottom"] <= bottom for x0,top,x1,bottom in skipped):
                        continue
                    lines.setdefault(round(word["top"]/3),[]).append(word)
                page_elements = []
                for _,group in sorted(lines.items()):
                    group.sort(key=lambda w:w["x0"])
                    box=[min(w["x0"] for w in group),min(w["top"] for w in group),max(w["x1"] for w in group),max(w["bottom"] for w in group)]
                    try:
                        region=pdf_region(source,box,sha)
                    except ValueError:
                        issues.append(f"page_{number}:invalid_native_region")
                        continue
                    page_elements.append(_element(document,"paragraph"," ".join(w["text"] for w in group),[region],section_path=[f"page {number}"],issues=["text_encoding_review_required"] if bad else []))
                notes=[{"note_id":identity("note",document["document_id"],e["source_regions"]),"text":e["text"],"source_regions":e["source_regions"],"applies_to":"page_context_unresolved","scope_review_status":"pending"} for e in page_elements if re.match(r"^(?:\*|notes?\b|注[：:]|备注|備註)",e["text"],re.I)]
                for table in page_tables:
                    above=[e for e in page_elements if e["source_regions"][0]["bbox_norm"][3] <= table["source_regions"][0]["bbox_norm"][1]]
                    table["title"]=" | ".join(e["text"] for e in above[-3:])
                    table["title_relation"]="preceding_source_text_unverified"
                    table["notes"]=notes
                    for row in table["rows"]:
                        row["context_note_ids"]=[n["note_id"] for n in notes]
                route="needs_ocr" if len(re.sub(r"\s","",text)) < 25 or bad else "native"
                page_regions=[]
                for index,image in enumerate(page.images):
                    box=(image["x0"],image["top"],image["x1"],image["bottom"])
                    try:
                        region=pdf_region(source,box,sha)
                    except ValueError:
                        issues.append(f"page_{number}:invalid_image_region")
                        continue
                    figures.append({"figure_id":identity("figure",document["document_id"],region,index),"document_id":document["document_id"],"document_version":document["document_version"],"source_regions":[region],"source_image_index":index,"caption":None,"caption_relation":"unconfirmed","ocr_text":None,"visual_description":None,"reviewed_description":None,"review_status":"pending","issues":["image_semantics_not_reviewed"]})
                    page_regions.append(region)
                    inside=[w for w in words if box[0] <= w["x0"] and w["x1"] <= box[2] and box[1] <= w["top"] and w["bottom"] <= box[3]]
                    area=(box[2]-box[0])*(box[3]-box[1]);cw=source.cropbox[2]-source.cropbox[0];ch=source.cropbox[3]-source.cropbox[1]
                    if route=="native" and area >= cw*ch*.12 and sum(len(w["text"]) for w in inside)<25:
                        queue.append({"queue_id":identity("ocr-queue",document["document_id"],region),"document_id":document["document_id"],"source_path":document["source_path"],"source_sha256":sha,"source_regions":[region],"reason":"raster_region_without_native_text","status":"pending_OCR_or_visual_review","requested_engine":"abbyy"})
                if route=="needs_ocr":
                    region=pdf_region(source,source.cropbox,sha)
                    queue.append({"queue_id":identity("ocr-queue",document["document_id"],region),"document_id":document["document_id"],"source_path":document["source_path"],"source_sha256":sha,"source_regions":[region],"reason":"native_encoding_failure" if bad else "short_or_empty_native_text","status":"pending_OCR_or_visual_review","requested_engine":"abbyy"})
                elements.extend(page_elements)
                tables.extend(page_tables)
                pages.append({"document_id":document["document_id"],"source_sha256":sha,"page_index":number-1,"page_number":number,"page_route":route,"text_characters":len(text),"native_text":text,"native_text_sha256":text_sha256(text),"reading_order_review_status":"pending","text_quality":"encoding_suspect" if bad else "native_text_available" if text.strip() else "empty_or_vector","table_count":len(page_tables),"figure_count":len(page.images),"language_detected":language_of(text),"language_review_status":"pending","source_regions":[pdf_region(source,source.cropbox,sha)],"status":"partial" if route=="needs_ocr" else "native_extracted_pending_review"})
            finally:
                source.close()
    cover=next((p for p in pages if p["page_number"]==1),None)
    subjects=[{"text":text,"role":"cover_text_candidate","source_regions":cover["source_regions"],"review_status":"pending","coordinate_precision":"whole_page"} for text in cover["native_text"].splitlines()[:25] if 2<len(text)<200] if cover else []
    return {"pages":pages,"elements":elements,"tables":tables,"figures":figures,"issues":sorted(set(issues)),"subject_evidence":subjects,
            "ocr_queue":queue,"total_source_pages":total,"status":"partial" if queue or issues else "usable" if elements or tables else "no_body"}


def parse_document(root: Path, task: dict, artifact_dir: Path) -> dict:
    """Validate immutable bytes, parse one source and retain pending semantic boundaries."""
    root=Path(root).resolve()
    path=source_path(root,task["source_path"])
    if not path.is_file() or file_sha256(path)!=task["source_sha256"]:
        raise ValueError("Missing or changed source")
    artifact_dir=Path(artifact_dir).resolve()
    if not artifact_dir.is_relative_to(root/"data/knowledge"):
        raise ValueError("K3 derived artifacts must remain inside knowledge workspace")
    document=_document(task);profile=task.get("profile",task.get("parse_profile",{}));started=time.perf_counter()
    if task["format"]=="pdf":
        result=_pdf(path,document,profile)
    elif task["format"]=="html":
        result=_html(path,document,profile)
    elif task["format"] in {"json","rendered_dom_json"}:
        result=_json(path,document,profile,artifact_dir)
    else:
        result={"pages":[],"elements":[],"tables":[],"figures":[],"status":"parse_failed","issues":["unsupported_source_format"]}
    cleaned="\n".join(p["native_text"] for p in result["pages"]) if task["format"]=="pdf" else "\n".join([e["text"] for e in result["elements"]]+[" | ".join(row["values"]) for table in result["tables"] for row in table["rows"]])
    detected=Counter(e.get("language_detected","und") for e in result["elements"])
    character_weights=Counter()
    for element in result["elements"]:
        character_weights[element.get("language_detected","und")]+=len(element["text"])
    table_languages=Counter(language_of(" ".join(c["text"] for c in table["cells"])) for table in result["tables"])
    detected.update(table_languages)
    for table in result["tables"]:
        table_text=" ".join(c["text"] for c in table["cells"])
        character_weights[language_of(table_text)]+=len(table_text)
    if task["format"]=="pdf":
        character_weights=Counter()
        for page in result["pages"]:
            character_weights[page["language_detected"]]+=len(page["native_text"])
    language_profile={"document_id":document["document_id"],"profile_version":"body-script-triage:k3.1","method":"source_content_script_heuristic_not_human_language_review","detected_counts":dict(detected),"detected_character_weights":dict(character_weights),"primary_language":character_weights.most_common(1)[0][0] if character_weights else "und","review_status":"pending","language_spans":[{"element_id":e["element_id"],"language_detected":e.get("language_detected","und"),"source_regions":e["source_regions"],"review_status":"pending"} for e in result["elements"]],"source_locale_hint":task.get("locale"),"locale_not_used_as_body_language":True}
    if task["format"]=="pdf":
        language_profile["language_spans"]=[{"span_id":identity("language-span",document["document_id"],page["source_regions"]),"span_kind":"page","page_number":page["page_number"],"language_detected":page["language_detected"],"source_regions":page["source_regions"],"review_status":"pending","text_sha256":page["native_text_sha256"]} for page in result["pages"]]
    for table in result["tables"]:
        table_text=" ".join(c["text"] for c in table["cells"])
        language_profile["language_spans"].append({"span_id":identity("language-span",document["document_id"],"table",table["table_id"],table["source_regions"]),
            "span_kind":"table","table_id":table["table_id"],"language_detected":language_of(table_text),
            "source_regions":table["source_regions"],"review_status":"pending","text_sha256":text_sha256(table_text)})
    document.update(title=result.get("title") or document["title"],title_source_status="source_text_candidate" if result.get("title") else "catalog_hint_only",parse_status=result["status"],cleaned_text_sha256=text_sha256(cleaned),body_characters=len(cleaned),language_detected=language_profile["primary_language"],language_review_status="pending",body_selection=result.get("body_selection"),subject_evidence=result.get("subject_evidence",[]),source_title_regions=[r for e in result.get("subject_evidence",[]) if e["role"] in {"document_title","primary_heading"} for r in e["source_regions"]],issues=result.get("issues",[]))
    for key in ["elements","tables","figures"]:
        for record in result[key]:
            record.setdefault("document_id",document["document_id"])
            record.setdefault("document_version",document["document_version"])
            record.setdefault("source_sha256",document["source_sha256"])
            record["facts_approved"]=False
            record["eligible_for_import"]=False
    return {**result,"document":document,"issues":result.get("issues",[]),"language_profile":language_profile,
            "ocr_queue":result.get("ocr_queue",[]),"cleaned_text":cleaned,"elapsed_seconds":round(time.perf_counter()-started,6)}
