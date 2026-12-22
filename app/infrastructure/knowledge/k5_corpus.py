"""Offline K5 projections. Originals and K4 approval boundaries stay immutable."""
from __future__ import annotations

import hashlib
import json
import re


POLICY = "k5-semantic-original-v2"
MAX_BYTES = 3800  # UTF-8 byte guard, deliberately below the 4k rerank token limit.


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _source_text(proof):
    if "excerpt_text" in proof:
        return proof["excerpt_text"]
    return proof.get("original_text", proof.get("text", ""))


def _context(unit):
    """Only source identity, not reviewer opinions or eligibility prose."""
    scope = unit.get("source_scope")
    if isinstance(scope, str):
        return scope
    if not isinstance(scope, dict):
        return ""
    keys = ("source_title", "source_model", "model", "board_revision",
            "cpu_test_scope", "cpu_test_group", "source_test_group_heading")
    return "\n".join(f"{key}: {scope[key]}" for key in keys if scope.get(key))


def expand_physical_table(structure):
    """Expand only explicit spans. Missing cells remain absent, not empty values.

    Each logical cell points to its original physical cell; inheriting a rowspan
    repeats that original value and never invents a header or forward-fills NULL.
    """
    rows = structure["physical_rows"]
    grid = [dict() for _ in rows]
    for row_number, cells in enumerate(rows):
        column = 0
        for physical_column, cell in enumerate(cells):
            while column in grid[row_number]:
                column += 1
            rowspan, colspan = cell.get("rowspan", 1), cell.get("colspan", 1)
            if type(rowspan) is not int or type(colspan) is not int or min(rowspan, colspan) < 1:
                raise ValueError("invalid_explicit_cell_span")
            if row_number + rowspan > len(rows):
                raise ValueError("rowspan_exceeds_table")
            origin = {"row": row_number, "physical_column": physical_column,
                      "column": column, "rowspan": rowspan, "colspan": colspan,
                      "text": cell["text"], "tag": cell.get("tag", "td")}
            if cell.get("html_xpath"):
                origin["html_xpath"] = cell["html_xpath"]
            for r in range(row_number, row_number + rowspan):
                for c in range(column, column + colspan):
                    if c in grid[r]:
                        raise ValueError("overlapping_explicit_cell_spans")
                    grid[r][c] = origin
            column += colspan
    return grid


def _table_proof_index(structure, proofs):
    for i, proof in enumerate(proofs):
        if structure.get("packet_unit_id") and proof.get("packet_unit_id") == structure["packet_unit_id"]:
            return i
        path = proof.get("embedded_html_xpath") or proof.get("html_xpath")
        if structure.get("html_xpath") and path == structure["html_xpath"]:
            return i
    return None


def _native_paragraphs(text):
    """Break native prose on complete sentence/paragraph ends, never table lines."""
    if re.search(r"(?im)^\s*(?:SKU Chart|Processor Brand String|\|.*\|)\s*$", text):
        return [(text, "native_table_requires_structured_context")]
    # Native PDF line wrapping is not a semantic boundary. Only punctuation
    # followed by a new sentence starts a new atom; dependent continuations stay
    # with the preceding sentence so 'only if'/'except' is not detached.
    pieces = re.split(r"(?<=[.!?。！？])\s+(?=[A-Z\u3400-\u9fff])", text)
    result = []
    for piece in pieces:
        if result and re.match(r"(?i)^(?:however|otherwise|therefore|except|unless|only if|provided|but|and|or)\b", piece):
            result[-1] += "\n" + piece
        else:
            result.append(piece)
    return [(piece, None) for piece in result if piece.strip()]


def _pack_atoms(atoms, prefix, ceiling):
    """Return complete bodies with their original proof references; no truncation."""
    chunks, pending, texts, refs = [], [], [], []
    def flush():
        if texts:
            chunks.append(("\n".join(texts), list(refs)))
            texts.clear()
            refs.clear()
    for atom, evidence in atoms:
        if not atom.strip():
            continue
        if len((prefix + "\n\n" + atom).encode("utf-8")) > ceiling:
            flush()
            pending.append({"reason": "complete_atom_or_context_exceeds_budget",
                            "content_sha256": digest(atom), "utf8_bytes": len(atom.encode("utf-8")),
                            "projection_evidence": evidence})
            continue
        if texts and len((prefix + "\n\n" + "\n".join(texts + [atom])).encode("utf-8")) > ceiling:
            flush()
        texts.append(atom)
        refs.append(evidence)
    flush()
    return chunks, pending


def _table_atoms(unit):
    """Rows keep explicit headers, all non-table source context and source spans.

    If all context cannot fit, the table remains pending; selecting a convenient
    nearby note is not a semantic approval of its applicability.
    """
    proofs = unit.get("source_units", [])
    structures = unit.get("table_structures", [])
    table_proofs = {_table_proof_index(table, proofs) for table in structures}
    if None in table_proofs:
        return [], [{"reason": "table_has_no_matching_original_proof"}]
    context_indices = [i for i in range(len(proofs)) if i not in table_proofs]
    context = list(dict.fromkeys(_source_text(proofs[i]) for i in context_indices if _source_text(proofs[i])))
    projected, pending = [], []
    for table_index, table in enumerate(structures):
        try:
            grid = expand_physical_table(table)
        except (KeyError, ValueError) as exc:
            pending.append({"reason": str(exc), "table_index": table_index})
            continue
        if not grid:
            continue
        width = max((max(row, default=-1) + 1 for row in grid), default=0)
        header_rows = []
        for i, row in enumerate(table["physical_rows"]):
            if row and (all(cell.get("tag") == "th" for cell in row) or
                        all("/thead/" in cell.get("html_xpath", "") for cell in row)):
                header_rows.append(i)
            else:
                break
        # TD-only tables have no machine-approved header. Repeat the first row
        # explicitly as a physical source row without naming it a column header.
        first_row_context = [] if header_rows else [0]
        full_width_rows = [i for i, row in enumerate(table["physical_rows"])
                           if len(row) == 1 and row[0].get("colspan", 1) == width and width > 1]
        repeated = sorted(set(header_rows + first_row_context + full_width_rows))
        heading = []
        for i in repeated:
            values = []
            for c in sorted(grid[i]):
                values.append(f"C{c + 1}: {grid[i][c]['text']}")
            role = "Original header" if i in header_rows else "Original physical context row"
            heading.append(f"{role} {i + 1}: " + " | ".join(values))
        prefix = "\n".join(x for x in [*context, *heading] if x)
        atoms = []
        for i, row in enumerate(grid):
            if i in repeated:
                continue
            values = []
            for c in sorted(row):
                labels = list(dict.fromkeys(grid[h][c]["text"] for h in header_rows if c in grid[h]))
                label = " / ".join(labels)
                values.append(f"C{c + 1}" + (f" [{label}]" if label else "") + f": {row[c]['text']}")
            text = f"Original row {i + 1}: " + " | ".join(values)
            atoms.append((text, {"kind": "physical_table_rows", "table_index": table_index,
                                "table_proof_index": _table_proof_index(table, proofs),
                                "row_indices": [i], "repeated_row_indices": repeated,
                                "header_row_indices": header_rows, "context_proof_indices": context_indices,
                                "physical_cell_origins": list({(v['row'], v['physical_column']): v for v in row.values()}.values())}))
        if not atoms:
            atoms = [("", {"kind": "physical_table_context", "table_index": table_index})]
            if len(prefix.encode()) <= MAX_BYTES:
                projected.append((prefix, [{"kind": "physical_table_context", "table_index": table_index,
                                            "table_proof_index": _table_proof_index(table, proofs),
                                            "context_proof_indices": context_indices,
                                            "repeated_row_indices": repeated}]))
            else:
                pending.append({"reason": "table_context_exceeds_budget", "table_index": table_index})
            continue
        groups, gaps = _pack_atoms(atoms, "\n\n".join(x for x in (_context(unit), prefix) if x), MAX_BYTES)
        for body, refs in groups:
            projected.append(("\n\n".join(x for x in (prefix, body) if x), refs))
        for gap in gaps:
            gap["table_index"] = table_index
        pending.extend(gaps)
    return projected, pending


def project_unit(unit: dict) -> tuple[list[dict], list[dict]]:
    """V2: complete source rows and actual paragraph proofs, with full disposition."""
    uid = unit["unit_id"]
    if not unit.get("eligible_for_explanation_test"):
        return [], [{"unit_id": uid, "reason": "not_eligible"}]
    if digest(unit["content"]) != unit["content_sha256"]:
        raise ValueError("K4 content hash mismatch")
    if any(unit.get(k) is not False for k in ("eligible_for_import", "eligible_for_online", "eligible_for_rule_use", "facts_approved")):
        raise ValueError("unexpected K4 authority")
    proofs = unit.get("source_units", [])
    prefix, projected, pending = _context(unit), [], []
    if unit.get("chunk_type") == "table_rows" and proofs and all("value_json" in p for p in proofs):
        atoms = [(canonical(p["value_json"]), {"kind": "json_rows", "proof_indices": [i]})
                 for i, p in enumerate(proofs)]
        projected, pending = _pack_atoms(atoms, prefix, MAX_BYTES)
    elif unit.get("table_structures"):
        projected, pending = _table_atoms(unit)
        # Long table context is also retained as source paragraphs, so failure to
        # project a table does not silently remove a separately useful explanation.
        table_proofs = {_table_proof_index(t, proofs) for t in unit["table_structures"]}
        atoms = [(_source_text(p), {"kind": "source_paragraph", "proof_index": i})
                 for i, p in enumerate(proofs) if i not in table_proofs]
        extra, gaps = _pack_atoms(atoms, prefix, MAX_BYTES)
        projected.extend(extra)
        pending.extend(gaps)
    elif proofs and all("html_xpath" in p or "embedded_html_xpath" in p for p in proofs):
        # Individual physical cells without a reviewed grid must not lose the
        # associated notices. Keep the existing complete K4 table body if it fits.
        if unit.get("chunk_type") == "table_rows":
            if len((prefix + "\n\n" + unit["content"]).encode()) <= MAX_BYTES:
                projected = [(unit["content"], [{"kind": "complete_reviewed_unit"}])]
            else:
                pending = [{"reason": "table_requires_reviewed_row_context_map"}]
        else:
            atoms = [(_source_text(p), {"kind": "source_paragraph", "proof_index": i}) for i, p in enumerate(proofs)]
            projected, pending = _pack_atoms(atoms, prefix, MAX_BYTES)
    else:
        body = unit["content"]
        if len((prefix + "\n\n" + body).encode()) <= MAX_BYTES:
            projected = [(body, [{"kind": "complete_reviewed_unit"}])]
        elif proofs and all("page_number" in p and _source_text(p) for p in proofs):
            atoms = []
            for i, p in enumerate(proofs):
                for text, reason in _native_paragraphs(_source_text(p)):
                    if reason:
                        pending.append({"reason": reason, "proof_index": i})
                    else:
                        atoms.append((text, {"kind": "native_prose", "proof_index": i,
                                             "excerpt_sha256": digest(text), "excerpt_text": text}))
            projected, gaps = _pack_atoms(atoms, prefix, MAX_BYTES)
            pending.extend(gaps)
        else:
            projected, pending = _pack_atoms([(body, {"kind": "complete_reviewed_unit"})], prefix, MAX_BYTES)
    chunks = []
    for index, (body, evidence) in enumerate(projected):
        text = "\n\n".join(x for x in (prefix, body) if x)
        if len(text.encode("utf-8")) > MAX_BYTES:
            raise ValueError("projection exceeds frozen budget")
        chunk_id = "k5:" + digest(canonical([POLICY, uid, index, digest(text)]))
        chunk = {k: unit[k] for k in ("document_id", "document_version", "source_path", "source_sha256", "source_url", "source_regions", "source_scope")}
        chunk.update(chunk_id=chunk_id, parent_unit_id=uid, canonical_evidence_id=chunk_id,
                     content=body, content_sha256=digest(body), embedding_text=text,
                     embedding_text_sha256=digest(text), language_tag=unit.get("language_tag", "und"),
                     projection_policy=POLICY, projection_evidence=evidence,
                     representation_kind=unit.get("content_kind"), conditions=unit.get("conditions", []),
                     usage_constraints=unit.get("usage_constraints", unit.get("restrictions", [])),
                     eligible_for_explanation_test=True, eligible_for_import=False,
                     eligible_for_online=False, eligible_for_rule_use=False, facts_approved=False)
        chunks.append(chunk)
    for gap in pending:
        gap.update(unit_id=uid, document_id=unit["document_id"], source_sha256=unit["source_sha256"])
    return chunks, pending
