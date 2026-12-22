"""Offline K4 qualification: source observations are never hardware-rule approvals."""
from collections import OrderedDict
import gzip
import io
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from .contracts import canonical_json, file_sha256, identity, source_path, text_sha256, token_estimate

VERSION = "oria.knowledge.k4.admission:v1"
OLD = "data/knowledge/batches/k4-full-corpus-20261026"
K3 = "data/knowledge/batches/k3-cleaning-matching-20261025/prepared"
FATAL = {"ocr_content_semantic_review_pending", "ocr_content_review_required",
         "text_encoding_review_required", "multi_column_reading_order_pending",
         "mixed_script_reading_order_pending", "interleaved_or_spaced_glyph_layout_suspected",
         "cross_page_footnote_pending", "extracted_text_provenance_review_required", "figure_context_pending"}
TECHNICAL = re.compile(r"(?i)\b(?:BIOS|UEFI|CPU|processor|DDR[345]?|DRAM|DIMM|memory|XMP|EXPO|ECC|PSU|power supply|modular|EPS|SATA|PCIe|PCI-E|USB|M\.2|HDMI|DisplayPort|SSD|HDD|NVMe|cooler|heatsink|motherboard|benchmark|PassMark|Blender|3DMark|driver|render|socket)\b|处理器|處理器|内存|記憶體|メモリ|供电|供電|电源|電源|接口|插槽|主板|散热|散熱|グラフィックス|プロセッサ|マザーボード|ストレージ")
LEGAL = re.compile(r"(?i)copyright|all rights reserved|limitation of liability|免責聲明|免责声明|版權說明|版权说明|著作権|免責事項")
SITE = re.compile(r"(?i)(?:cookie|クッキー).{0,160}(?:privacy|consent|agree|同意|隱私|隐私|プライバシー)|(?:privacy|プライバシー|隱私|隐私).{0,160}(?:cookie|クッキー)|production.*support period|security support period|製造期間|生産期間")


def official_article_role(url):
    parsed = urlsplit(url or "")
    host = parsed.hostname or ""
    if re.search(r"(?:^|\.)(?:community|forum|forums)(?:\.|$)", host):
        return False
    publishers = ("asus.com", "asus.com.cn", "msi.com", "msi.cn", "gigabyte.com", "asrock.com", "asrockchina.com",
                  "intel.com", "amd.com", "micron.com", "crucial.com", "crucial.cn", "kingston.com", "corsair.com",
                  "seasonic.com", "antec.com", "noctua.at", "kioxia.com", "fractal-design.com", "nvidia.com",
                  "support.microsoft.com", "learn.microsoft.com", "blender.org", "passmark.com", "3dmark.com", "benchmarks.ul.com")
    known = any(host == domain or host.endswith("." + domain) for domain in publishers)
    return known and bool(re.search(r"(?i)(?:/support/(?:faq|articles)/|/sales/faqs|/support/ssd|/faq(?:s)?(?:/|$)|/knowledgebase/)", parsed.path))


def scope_key(chunk, document):
    return "|".join((document["format"], chunk.get("language_tag", "und"), chunk.get("extraction_method", "unknown")))


def ordinary_screen(chunk, document):
    """Triage only; passing this screen is not semantic approval."""
    text = chunk.get("content", "")
    reasons = []
    if chunk.get("chunk_type") not in {"paragraph", "faq"}:
        reasons.append("not_ordinary_prose")
    if set(chunk.get("issues", [])) & FATAL:
        reasons.append("unresolved_extraction_risk")
    if chunk.get("language_tag") not in {"en", "zh", "ja"}:
        reasons.append("language_not_qualified")
    if not 50 <= chunk.get("token_count", 0) <= 1800:
        reasons.append("fragment_context_or_size_needs_review")
    if not re.search(r"[.!?。！？]", text):
        reasons.append("no_complete_prose_sentence")
    if not TECHNICAL.search(text):
        reasons.append("outside_technical_knowledge_scope")
    if LEGAL.search(text):
        reasons.append("legal_or_publication_metadata")
    if SITE.search(text):
        reasons.append("site_consent_or_lifecycle_notice")
    if re.search(r"(?i)(?:refer to|see|shown in|following|below|above).{0,30}(?:table|figure|diagram)|(?:见|如下|下表|上表|如图|下图|上图)", text):
        reasons.append("unresolved_table_or_figure_dependency")
    if re.search(r"(?i)\[image alt:|@font-face|javascript|loading\.\.\.|subscribe|please enter.*email", text):
        reasons.append("ui_or_derived_marker")
    if chunk.get("cross_page_note_links"):
        reasons.append("note_row_assignment_pending")
    if document.get("format") == "rendered_dom_json" and len(re.findall(r"(?i)checksum|first release|update cpu microcode", text)) > 2:
        reasons.append("flattened_release_notes_without_version_rows")
    # Lists of connectors, picture labels and catalogue values are not ordinary
    # explanatory prose merely because one warning sentence appears nearby.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    short = sum(len(line) < 35 and not re.search(r"[.!?。！？]", line) for line in lines)
    if len(lines) >= 8 and short / len(lines) > .55:
        reasons.append("label_grid_or_step_context_needs_review")
    if not re.search(r"(?i)\b(?:is|are|must|should|can|not|with|before|when|if|install|requires|supports|connect)\b|支持|需要|安装|必须|注意|可以|不可|する|ます|必要|場合", text):
        reasons.append("prose_semantics_not_established")
    return list(dict.fromkeys(reasons))


class SourceEvidence:
    """Reopen exact immutable sources; no fuzzy text replacement or external I/O."""
    def __init__(self, root):
        self.root = Path(root)
        self.cache = OrderedDict()
        self.literal_checks = 0
        self.literal_failures = 0
        self.verified_sources = set()

    def path(self, document):
        path = source_path(self.root, document["source_path"])
        key = (str(path), document["source_sha256"])
        if key not in self.verified_sources:
            if file_sha256(path) != document["source_sha256"]:
                raise ValueError("Original source bytes changed")
            self.verified_sources.add(key)
        return path

    def _cached(self, key, build):
        if key not in self.cache:
            self.cache[key] = build()
            while len(self.cache) > 48:
                self.cache.popitem(last=False)
        self.cache.move_to_end(key)
        return self.cache[key]

    @staticmethod
    def pointer(value, expression):
        for part in expression[1:].split("/") if expression else []:
            if re.search(r"~(?![01])", part):
                raise ValueError("Invalid source pointer escape")
            part = part.replace("~1", "/").replace("~0", "~")
            value = value[int(part)] if isinstance(value, list) else value[part]
        return value

    def html_tree(self, document):
        from lxml import html
        key = (document["source_sha256"], "html")
        def build():
            raw = self.path(document).read_bytes()
            if raw.startswith(b"\x1f\x8b\x08"):
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                    raw = stream.read(32 * 1024 * 1024 + 1)
                if len(raw) > 32 * 1024 * 1024:
                    raise ValueError("Source transport bound exceeded")
            return html.document_fromstring(raw, parser=html.HTMLParser(encoding="utf-8", no_network=True)).getroottree()
        return self._cached(key, build)

    def text(self, document, region):
        if region["source_sha256"] != document["source_sha256"]:
            raise ValueError("Cross-source evidence")
        space = region["coordinate_space"]
        if space == "html_dom":
            nodes = self.html_tree(document).xpath(region["xpath"])
            if not nodes:
                raise ValueError("Missing original DOM node")
            return " ".join(" ".join(n.itertext()) for n in nodes)
        if space == "json_pointer":
            value = self._cached((document["source_sha256"], "json"), lambda: json.loads(self.path(document).read_text("utf-8-sig")))
            value = self.pointer(value, region["json_pointer"])
            embedded = region.get("transform", {}).get("embedded_html_xpath")
            if embedded:
                from lxml import html
                nodes = html.document_fromstring(value).getroottree().xpath(embedded)
                if not nodes:
                    raise ValueError("Missing original embedded HTML node")
                return " ".join(" ".join(n.itertext()) for n in nodes)
            return value if isinstance(value, str) else canonical_json(value)
        if space == "cropbox_rotated_display":
            key = (document["source_sha256"], "pdf", region["page_index"])
            def build():
                import pypdfium2 as pdfium
                with pdfium.PdfDocument(str(self.path(document))) as pdf:
                    page = pdf[region["page_index"]]
                    try:
                        if any(abs(a-b) > .15 for a,b in zip(page.get_size(), (region["page_width"],region["page_height"]))):
                            raise ValueError("Original page dimensions differ")
                        textpage = page.get_textpage()
                        try:
                            return textpage.get_text_range()
                        finally:
                            textpage.close()
                    finally:
                        page.close()
            return self._cached(key, build)
        raise ValueError("Unsupported source evidence")

    def literals(self, chunk, document):
        failures = []
        for unit in chunk.get("source_units", []):
            self.literal_checks += 1
            actual = "\n".join(self.text(document, region) for region in unit["source_regions"])
            if " ".join(unit["text"].split()) not in " ".join(actual.split()):
                failures.append(unit["element_id"])
                self.literal_failures += 1
        return failures

    def corrected_html_section(self, chunk, document):
        if document.get("format") != "html":
            return chunk, None
        tree = self.html_tree(document)
        titles = tree.xpath("/html/head/title")
        if not titles or not " ".join(titles[0].itertext()).strip():
            return chunk, None
        title = " ".join(" ".join(titles[0].itertext()).split())
        section = [title]
        first = chunk["content"].splitlines()[0].strip()
        if chunk["chunk_type"] == "faq" and first.endswith(("?", "？")):
            section.append(first)
        if section == chunk.get("section_path"):
            return chunk, None
        record = dict(chunk)
        record["prior_chunk_id"] = chunk["chunk_id"]
        record["prior_section_path"] = chunk.get("section_path", [])
        record["section_path"] = section
        record["chunker_version"] = "original-dom-title-section-repair:k4.admission.1"
        record["chunk_id"] = identity("k4-admission-section-chunk", chunk["chunk_id"], section, chunk["content_sha256"])
        record["embedding_text"] = "\n".join([*section, record["content"]])
        record["embedding_text_sha256"] = text_sha256(record["embedding_text"])
        record["token_count"] = token_estimate(record["embedding_text"])
        proof = {"repair_id": identity("k4-section-review", chunk["chunk_id"], section),
                 "source_sha256": document["source_sha256"], "input_chunk_id": chunk["chunk_id"],
                 "replacement_chunk_id": record["chunk_id"], "kind": "source_dom_section_repair",
                 "title_xpath": "/html/head/title", "original_title": title,
                 "prior_section_path": chunk.get("section_path", []), "new_section_path": section,
                 "content_changed": False, "source_modified": False}
        return record, proof

    def table_context_projection(self, chunk, document, table_review):
        scope = dict(table_review["scope_review"])
        groups, group_proofs = [], []
        for region in table_review.get("source_regions", []):
            pointer = region.get("json_pointer", "")
            if region.get("coordinate_space") != "json_pointer" or not pointer.startswith("/result/downloads/"):
                continue
            value = self._cached((document["source_sha256"], "json"), lambda: json.loads(self.path(document).read_text("utf-8-sig")))
            self.pointer(value, pointer)
            for piece in pointer[1:].split("/"):
                label = piece.replace("~1", "/").replace("~0", "~")
                if re.match(r"(?i)^Memory by\s+\S", label) and label not in groups:
                    groups.append(label)
                    group_proofs.append({"source_sha256": document["source_sha256"], "json_pointer": pointer,
                                         "kind": "source_json_group_key", "group_key": label})
        scope["table_test_group_labels"] = groups
        labels = []
        model = scope.get("source_model")
        if model:
            model_label = "Requested model (official endpoint request scope)" if scope["scope_authority"] == "official_endpoint_request_model_scope" else "Source model"
            labels.append(model_label + ": " + model)
        if scope.get("board_revision"):
            labels.append("Source board revision: " + scope["board_revision"])
        if scope.get("cpu_test_scope"):
            labels.append("Source CPU test selection: " + scope["cpu_test_scope"])
        labels += ["Source test group: " + label for label in groups]
        if not labels:
            raise ValueError("Reviewed table lacks a rendered source scope")
        context = "\n".join(labels)
        content = context + "\n\n" + chunk["content"]
        projection = {**chunk, "prior_chunk_id": chunk["chunk_id"], "original_table_content": chunk["content"],
                      "original_content_sha256": chunk["content_sha256"], "content": content,
                      "content_sha256": text_sha256(content), "embedding_text": content,
                      "embedding_text_sha256": text_sha256(content), "token_count": token_estimate(content),
                      "reviewed_source_scope": scope, "reviewed_source_role": table_review["table_role"],
                      "table_test_group_proofs": group_proofs,
                      "content_kind": "reviewed_source_context_plus_original_table_fields",
                      "chunker_version": "source-scope-complete-table:k4.admission.1"}
        projection["chunk_id"] = identity("k4-admission-table-context", chunk["chunk_id"], scope, content)
        proof = {"review_id": identity("k4-table-context-review", chunk["chunk_id"], scope, group_proofs),
                 "kind": "source_table_context_repair", "source_sha256": document["source_sha256"],
                 "document_id": document["document_id"], "document_version": document["document_version"],
                 "input_chunk_id": chunk["chunk_id"], "replacement_chunk_id": projection["chunk_id"],
                 "original_content_sha256": chunk["content_sha256"], "reviewed_source_scope": scope,
                 "table_review_id": table_review["review_id"], "source_regions": table_review["source_regions"],
                 "table_test_group_proofs": group_proofs, "scope_review_evidence": table_review["scope_review_evidence"],
                 "method": "render_verified_source_scope_and_original_JSON_test_group_keys_no_wider_inference"}
        return projection, proof


def decision_record(record, kind, admitted, reasons, evidence_ids, replacement_id=None):
    if kind not in {"chunk", "candidate"} or type(admitted) is not bool:
        raise ValueError("Invalid admission kind or boolean")
    if admitted and not evidence_ids:
        raise ValueError("Admission requires semantic review evidence")
    key = "input_chunk_id" if kind == "chunk" else "input_candidate_id"
    source_id = record["chunk_id"] if kind == "chunk" else record["candidate_id"]
    payload = {key: source_id, "document_id": record["document_id"],
               "document_version": record["document_version"], "source_sha256": record["source_sha256"],
               "decision": "admit_explanation_test" if admitted and kind == "chunk" else "verified_source_observation" if admitted else "quarantine",
               "reason_codes": sorted(set(reasons)), "review_evidence_ids": sorted(set(evidence_ids)),
               "eligible_for_explanation_test": admitted, "eligible_for_rule_use": False,
               "eligible_for_import": False, "eligible_for_online": False, "facts_approved": False,
               "review_policy_version": VERSION}
    if kind == "chunk":
        payload["input_content_sha256"] = record["content_sha256"]
    else:
        payload["content_verified"] = admitted
        payload["scope_verified"] = admitted
        payload["identity_verified"] = False
        payload["chunk_ids"] = record["chunk_ids"]
    if replacement_id:
        payload["replacement_chunk_id"] = replacement_id
    payload["review_id"] = identity("k4-admission-decision", payload)
    return payload
