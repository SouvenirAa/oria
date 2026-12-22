"""Read RAM pack units without changing the immutable source specifications.

The returned quantity describes the sellable pack, not the order quantity.  A
price can only be scaled by pack count when each module has the same capacity.
"""

from decimal import Decimal, ROUND_HALF_UP
import re
import unicodedata


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if number > 0 else None
    except (TypeError, ValueError):
        return None


def parse_memory_units(name, raw_record=None, parameters=()):
    """Return explicit DDR/capacity/pack evidence from a name and visible fields.

    Raw OpenDB modules are considered, but inconsistent name/raw facts are
    exposed in ``conflicts`` instead of silently selecting one of them.
    ``NxM`` in RAM names means N modules of M GB; ``MGBxN`` means the reverse.
    A bare capacity without a pack marker is assumed a single module only when
    the name/visible capacity description does not say kit/套装/套条.
    """
    raw = raw_record or {}
    name_text = unicodedata.normalize("NFKC", str(name or "")).upper()
    details = " ".join(str(p.get("raw") or p.get("value") or "")
                       if isinstance(p, dict) else str(p) for p in parameters)
    text = name_text + " " + unicodedata.normalize("NFKC", details).upper()
    text = text.replace("×", "X").replace("*", "X")
    ddr = re.search(r"(?<![A-Z0-9])(DDR[2345]L?)(?![A-Z0-9])", text)
    generation = ddr[1].replace("L", "") if ddr else raw.get("ram_type")
    pack_candidates = []
    pack_spans = []
    evidence = []
    # Require a GB/G unit or surrounding parentheses to avoid DDR5-6000 etc.
    for match in re.finditer(r"(?<![A-Z0-9])(\d{1,2})\s*X\s*(\d{1,3}(?:\.\d+)?)\s*(?:GB|G)(?![A-Z])", text):
        pack_candidates.append((int(match[1]), float(match[2])))
        pack_spans.append(match.span())
        evidence.append(match[0])
    for match in re.finditer(r"(?<![A-Z0-9])(\d{1,3}(?:\.\d+)?)\s*(?:GB|G)\s*X\s*(\d{1,2})(?!\d)", text):
        # "2Gx8 2Rx8" is the DRAM chip organization, not eight 2 GB sticks.
        if (float(match[1]) <= 4 and "GB" not in match[0]
                and re.match(r"\s+\d+R\s*X\s*\d+", text[match.end():])):
            continue
        pack_candidates.append((int(match[2]), float(match[1])))
        pack_spans.append(match.span())
        evidence.append(match[0])
    for match in re.finditer(r"\((\d{1,2})\s*X\s*(\d{1,3})\)", text):
        pack_candidates.append((int(match[1]), float(match[2])))
        pack_spans.append(match.span())
        evidence.append(match[0])
    for match in re.finditer(r"(\d{1,2})\s*条\s*(\d{1,3})\s*(?:GB|G)", text):
        pack_candidates.append((int(match[1]), float(match[2])))
        pack_spans.append(match.span())
        evidence.append(match[0])
    for match in re.finditer(r"(?<![A-Z0-9])(\d{1,3}(?:\.\d+)?)\s*(?:GB|G)\s*(\d{1,2})\s*枚(?:組)?", text):
        pack_candidates.append((int(match[2]), float(match[1])))
        pack_spans.append(match.span())
        evidence.append(match[0])
    modules = raw.get("modules") or {}
    raw_count, raw_each = _number(modules.get("quantity")), _number(modules.get("capacity_gb"))
    conflicts = []
    unique_packs = sorted(set(pack_candidates))
    if len(unique_packs) > 1:
        conflicts.append("multiple_explicit_pack_counts")
    pack = unique_packs[0] if len(unique_packs) == 1 else None
    if raw_count and raw_each:
        raw_pack = (int(raw_count), raw_each)
        if pack and pack != raw_pack:
            conflicts.append("name_and_raw_modules_disagree")
        elif not pack:
            pack = raw_pack
            evidence.append("raw_record.modules")
    capacities = [float(n) for n in re.findall(r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)\s*(?:GB|G)(?![A-Z])", name_text)]
    raw_total = _number(raw.get("capacity"))
    if pack:
        count, each = pack
        total = count * each
        if raw_total and abs(raw_total - total) > 0.01:
            conflicts.append("raw_total_and_pack_disagree")
        standalone = [float(m[1]) for m in re.finditer(r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)\s*(?:GB|G)(?![A-Z])", text[:len(name_text)])
                      if not any(start <= m.start() < end for start, end in pack_spans)]
        if standalone and abs(standalone[0] - total) > 0.01:
            conflicts.append("name_total_and_pack_disagree")
    else:
        total = capacities[0] if capacities else raw_total
        unresolved_kit = bool(re.search(r"\bKIT\b|套装|套条|双通道", text))
        count = None if unresolved_kit or not total else 1
        each = total if count == 1 else None
        if total and count == 1:
            evidence.append("single_capacity_without_pack_marker")
    return {"ddr_generation": generation, "module_count": count,
            "per_module_capacity_gb": each, "total_capacity_gb": total,
            "quantity_evidence": evidence, "conflicts": conflicts,
            "quantity_basis": "explicit_pack" if pack else "single_or_unknown"}


def scale_memory_pack_price(source_price_minor, local_units, source_units):
    """Derive local-pack price only from equal modules, never price-per-GB."""
    if local_units.get("conflicts") or source_units.get("conflicts"):
        return None
    if (local_units.get("ddr_generation") and source_units.get("ddr_generation")
            and local_units["ddr_generation"] != source_units["ddr_generation"]):
        return None
    local_each = local_units.get("per_module_capacity_gb")
    source_each = source_units.get("per_module_capacity_gb")
    local_count = local_units.get("module_count")
    source_count = source_units.get("module_count")
    if not all((local_each, source_each, local_count, source_count)) or local_each != source_each:
        return None
    if type(source_price_minor) is not int or source_price_minor <= 0:
        return None
    amount = Decimal(source_price_minor) * Decimal(local_count) / Decimal(source_count)
    return {"reference_price_minor": int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
            "source_total_price_minor": source_price_minor,
            "source_module_count": source_count, "local_module_count": local_count,
            "per_module_capacity_gb": local_each,
            "formula": f"source_total_price_minor / {source_count} * {local_count}",
            "price_kind": "pack_quantity_derived_reference" if local_count != source_count else "observed_pack_reference"}
