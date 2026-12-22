"""Assess public search candidates for RAM/storage without accepting prices.

Identity/pack evidence is separate from amount extraction and currency handling.
No external requests or database operations are performed by this module.
"""

import json
import re
import unicodedata
from urllib.parse import urlsplit

from app.infrastructure.ingestion.memory_price_units import parse_memory_units
from app.infrastructure.ingestion.zol_matching import ReferenceMatcher


def norm(value):
    return unicodedata.normalize("NFKC", str(value or "")).upper()


def memory_family(value):
    text = norm(value)
    if "BIWIN" in text or "BLACK OPAL" in text or "佰维" in text:
        model = re.search(r"(?:DW|HX)\d+", text)
        if model:
            return model[0]
    # Acer's PREDATOR is an umbrella label, not a competing RAM model family.
    acer_family = re.search(r"PALLAS(?:\s*II)?|VESTA(?:\s*II)?|APOLLO|HERMES|HERA", text)
    if acer_family:
        return re.sub(r"\s+", "", acer_family[0])
    aliases = {"幻光戟": "TRIDENT Z", "幻锋戟": "TRIDENT Z5", "炫锋戟": "TRIDENT Z5",
               "焰光戟": "TRIDENT Z", "焰锋戟": "TRIDENT Z5", "皇家戟": "TRIDENT Z ROYAL",
               "焰刃": "RIPJAWS S5", "烈焰枪": "FLARE X5", "复仇者": "VENGEANCE", "统治者": "DOMINATOR",
               "铂胜": "BALLISTIX", "火神": "VULCAN", "冥神": "DARK", "幻镜": "XTREEM",
               "梦境": "XTREEM", "王者之剑": "NIGHT HAWK", "战神之刃": "ARES",
               "雷神之锤": "THOR", "开创者": "CREATE"}
    for left, right in aliases.items():
        text = text.replace(left, right)
    if "DDR5" in text and "TRIDENT Z ROYAL" in text:
        text = text.replace("TRIDENT Z ROYAL", "TRIDENT Z5 ROYAL")
    patterns = [r"TRIDENT\s*Z5(?:\s*ROYAL)?", r"TRIDENT\s*Z(?:\s*ROYAL)?", r"RIPJAWS(?:\s*(?:S5|M5|V|4))?",
                r"FLARE\s*X5", r"FLARE(?:\s*X)?", r"AEGIS", r"SNIPER(?:\s*X)?", r"ARES",
                r"VENGEANCE", r"DOMINATOR", r"BEAST", r"RENEGADE", r"IMPACT", r"PREDATOR", r"SAVAGE", r"FURY",
                r"LANCER(?:\s*BLADE|\s*NEON)?", r"(?:GAMMIX|SPECTRIX)\s*D\d+G?", r"(?<![A-Z0-9])D\d{2,3}G?(?![A-Z0-9])",
                r"ARMAX", r"NOVAKEY", r"CASTER", r"XPG\s*Z1", r"BALLISTIX", r"(?<![A-Z0-9])PRO(?![A-Z0-9])", r"DELTA", r"VULCAN(?:\s*Z)?",
                r"XTREEM", r"DARK(?:\s*Z)?", r"EXPERT", r"CLASSIC", r"CREATE", r"ELITE", r"NIGHT\s*HAWK",
                r"PALLAS(?:\s*II)?", r"VESTA(?:\s*II)?", r"APOLLO", r"HERMES", r"HERA", r"TOUGHRAM", r"HADES", r"THOR", r"AORUS", r"DW\d+", r"HT\d+"]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            family = re.sub(r"\s+", "", match[0])
            family = re.sub(r"^(?:GAMMIX|SPECTRIX)", "", family)
            return family
    return None


def memory_form(value):
    text = norm(value)
    if "笔记本" in text or re.search(r"SO[ -]?DIMM|SODIMM", text):
        return "sodimm"
    if "台式机" in text or re.search(r"(?<![A-Z0-9-])DIMM(?![A-Z0-9])|U[ -]?DIMM|[23]\d{2}[ -]?PIN", text):
        return "dimm"
    return None


def memory_speed(value, raw=None):
    if raw and isinstance(raw.get("speed"), (int, float)) and raw["speed"] > 0:
        return raw["speed"]
    text = norm(value)
    match = re.search(r"DDR[2345]L?[ -]+(\d{3,5})(?!\d|\s*G(?:B)?(?![A-Z]))|(?<!\d)(\d{3,5})\s*(?:MHZ|MT/S)", text)
    return int(next(group for group in match.groups() if group)) if match else None


def storage_capacity(name, raw=None):
    text = norm(name)
    for match in re.finditer(r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)\s*(TB|GB|T|G)(?![A-Z])", text):
        if re.match(r"\s*[/／]\s*S", text[match.end():]):
            continue
        if re.search(r"最高|速度|传输|读取|写入|UP TO", text[max(0, match.start()-8):match.start()]):
            continue
        return float(match[1]) * (1000 if match[2] in ("TB", "T") else 1)
    return (raw or {}).get("capacity")


def storage_capacities_equivalent(local_name, source_name, local_capacity, source_capacity):
    """Allow 2 TB vs 2048 GB notation, not arbitrary capacity-price scaling."""
    if not local_capacity or not source_capacity:
        return False
    if abs(float(local_capacity) - float(source_capacity)) < 0.01:
        return True
    for left, right, right_capacity in ((local_name, source_name, source_capacity),
                                        (source_name, local_name, local_capacity)):
        tb = re.search(r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)\s*(?:TB|T)(?![A-Z])", norm(left))
        gb = re.search(r"(?<![A-Z0-9.])(\d+(?:\.\d+)?)\s*(?:GB|G)(?![A-Z])", norm(right))
        if tb and gb and abs(float(tb[1]) * 1024 - float(right_capacity)) < 0.01:
            return True
    return False


def storage_model(value, brand):
    text = norm(value)
    for left, right in {"酷玩": "FIRECUDA ", "酷鱼": "BARRACUDA ", "酷狼": "IRONWOLF ",
                        "银河": "EXOS ", "蓝盘": "BLUE", "黑盘": "BLACK", "红盘": "RED",
                        "绿盘": "GREEN", "紫盘": "PURPLE", "金盘": "GOLD"}.items():
        text = text.replace(left, right)
    text = text.replace("固态", " ")
    text = re.sub(r"(?<![A-Z])EXOS\s+EXOS", "EXOS", text)
    # Brand-specific model grammars avoid treating M.2 / 2280 / SATA3 as a model.
    patterns = {
        "ADATA": r"LEGEND\s*\d+|MARS\s*\d+|ATOM\s*\d+|SX\d+|SU\d+|SP\d+[A-Z]?|(?<![A-Z0-9])S\d{1,3}(?!\d)|FALCON|SWORDFISH|PREMIUM",
        "AGI": r"(?<![A-Z0-9])AI818(?![A-Z0-9])",
        "ACER": r"GM\d+|FA\d+|SA\d+|RE\d+",
        "APACER": r"(?<![A-Z0-9])AS\d+[A-Z0-9]*(?![A-Z0-9])",
        "CORSAIR": r"MP\d+",
        "CRUCIAL": r"BX\d+|MX\d+|(?<![A-Z0-9])[MPT]\d{1,4}(?!\d)",
        "GIGABYTE": r"GP-[A-Z0-9-]+|AORUS\s*(?:NVME\s*)?GEN\s*\d+(?:\s*\d{4}[A-Z]*)?",
        "HP": r"(?<![A-Z0-9])EX900(?=\s*PLUS(?![A-Z0-9])|[^A-Z0-9]|$)",
        "INLAND": r"(?<![A-Z0-9])(?:TN320|QN450)(?![A-Z0-9])",
        "INTEL": r"(?:D3[- ]*)?[SP]\d{4}|\d{3,4}[SP]|(?<!\d)(?:530|750)(?!\d)",
        "KINGSTON": r"DC\d+[A-Z]?|KC\d+|A\d{3,4}|NV\d|UV\d+|V\d{3}|HYPERX\s*\dK|SAVAGE|FURY\s*RENEGADE(?:\s*G[45])?|FURY|PREDATOR|(?<![A-Z0-9])G2(?![A-Z0-9])",
        "LEXAR": r"EQ\d+|NM\d+|NQ\d+|NS\d+|PLAY|ARES",
        "MSI": r"M\d{3}|S\d{3}",
        "MICRON": r"(?<![A-Z0-9])(?:7400|5300|9300)(?![A-Z0-9])",
        "MUSHKIN": r"(?<![A-Z0-9])(?:ELEMENT|PILOT[- ]?E)(?![A-Z0-9])",
        "PATRIOT": r"(?<![A-Z0-9])(?:P220|P400|VP4000|VPN100)(?![A-Z0-9])",
        "PNY": r"CS\d+|CL\d+|XLR8",
        "SAMSUNG": r"(?<![A-Z0-9])(?:470|830|840|850|860|870|950|960|970|980|990|PM[A-Z0-9]+|SM[A-Z0-9]+|XP941)(?:\s*(?:EVO|PRO|QVO)(?:\s*PLUS)?)?",
        "SILICON POWER": r"[APSU]\d{2,3}|US\d+|UD\d+|XS\d+",
        "TEAMGROUP": r"MP\d+|MS\d+|G\d+|CX\d|GX\d|AX\d|QX|EX\d|Z\d{2,3}|VULCAN",
        "TOSHIBA": r"(?:THNS|HD|MG|DT|MQ)[A-Z0-9]+|(?:Q|A|TR|RC|RD|TL)\d{2,3}|X300|P300|N300|L200|S300|[A-Z]G\d+",
        "TRANSCEND": r"(?<![A-Z0-9])(?:MTE240S|SSD230S)(?![A-Z0-9])",
        "SEAGATE": r"ST\d+[A-Z0-9]+|FIRECUDA(?:\s*\d{3}[A-Z]?(?![A-Z0-9]))?|BARRACUDA(?:\s*\d{3}(?![A-Z0-9]))?|IRONWOLF|EXOS(?:\s*X?\d+(?![A-Z0-9]))?|SKYHAWK|SURVEILLANCE|MOMENTUS|ENTERPRISE|SUPER\s*SPEED|(?<!\d)600(?!\d)",
        "WESTERN DIGITAL": r"WDS?\d+[A-Z0-9]+|SN\d+[A-Z]*|HC\d+|AN\d+|BLACK\d*|BLUE|GREEN|RED|PURPLE|GOLD|AV[- ]?GP",
        "WD": r"WDS?\d+[A-Z0-9]+|SN\d+[A-Z]*|HC\d+|AN\d+|BLACK|BLUE|GREEN|RED|PURPLE|GOLD|AV[- ]?GP",
        "SK HYNIX": r"(?<![A-Z0-9])P(?:31|41)(?![A-Z0-9])",
        "BIWIN": r"(?<![A-Z0-9])(?:X|M|C|NV)\d{3,4}(?![A-Z0-9])",
        "NETAC": r"NV\d{3,4}|N\d{3,4}",
        "ORICO": r"(?<![A-Z0-9])Y[- ]?20(?![A-Z0-9])",
        "FANXIANG": r"S\d{3,4}",
        "KIOXIA": r"EXCERIA(?:\s*(?:PLUS|PRO))?(?:\s*G\d)?|RC\d{2}",
        "SANDISK": r"SSD\s*PLUS|ULTRA(?:\s*3D|\s*PLUS)?|EXTREME(?:\s*(?:PRO|II))?",
        "SABRENT": r"ROCKET(?:\s*(?:Q\d?|\d))?(?:\s*PLUS)?",
    }
    pattern = patterns.get("KINGSTON" if norm(brand) == "KINGSTON TECHNOLOGY" else norm(brand))
    if not pattern:
        return None
    matches = list(re.finditer(pattern, text))
    if not matches:
        return None
    # Specific SN/HC codes take precedence over the marketing BLACK/BLUE word.
    if norm(brand) in ("WESTERN DIGITAL", "WD"):
        specific = [m for m in matches if re.search(r"\d", m[0])]
        if specific:
            matches = specific
    if norm(brand) in ("PNY", "SEAGATE"):
        specific = [m for m in matches if re.match(r"C[SL]\d", m[0])] if norm(brand) == "PNY" else [m for m in matches if re.search(r"\d", m[0])]
        if specific:
            matches = specific
    return re.sub(r"[ -]|NVME", "", matches[0][0])


def storage_kind(source, raw=None):
    if raw and raw.get("storage_type"):
        return raw["storage_type"]
    url = source.get("source_url", "")
    if "/solid_state_drive/" in url:
        return "SSD"
    if "/hard_drives/" in url:
        return "HDD"
    return None


def storage_interface(value, raw=None):
    text = norm(str(value or "") + " " + str((raw or {}).get("interface") or ""))
    interfaces = set(re.findall(r"(?<![A-Z])SAS(?![A-Z])|SATA|NVME", text))
    return next(iter(interfaces)) if len(interfaces) == 1 else None


_BRAND_RESOLVER = ReferenceMatcher([], brand_aliases={
    "BIWIN": ["BIWIN", "佰维", "百维"],
    "KINGSTON": ["KINGSTON", "KINGSTON TECHNOLOGY", "金士顿"],
    "KINGBANK": ["KINGBANK", "金百达"], "NETAC": ["NETAC", "朗科"],
    "FANXIANG": ["FANXIANG", "梵想"], "SK HYNIX": ["SK HYNIX", "SKHYNIX", "海力士"],
})


def _primary_mpn_evidence(product, title, snippet, listing):
    """An exact complete part number in the product heading/leading summary.

    Do not search recommendations, URL query parameters or arbitrary substrings.
    Short marketing model numbers are not a unique part-number proof.
    """
    if listing:
        return None
    raw = product.get("raw_record") or {}
    parts = list((raw.get("metadata") or {}).get("part_numbers") or [])
    parts += [x.get("value") for x in (raw.get("identifiers") or {}).get("identifiers", [])
              if x.get("type") == "mpn"]
    parts = sorted({str(x).upper() for x in parts if x}, key=len, reverse=True)
    complete = [p for p in parts if not any(q != p and q.startswith(p) for q in parts)]
    # A search summary that repeats this product title is still primary context.
    lead = snippet.split("\n", 1)[0]
    title_head = norm(title).rstrip(". …")
    leading_product_summary = bool(title_head and norm(lead).startswith(title_head))
    for part in complete:
        code = re.sub(r"[^A-Z0-9]", "", part)
        if len(code) < 8 or not re.search(r"[A-Z]", code) or not re.search(r"\d", code):
            continue
        pattern = r"(?<![A-Z0-9])" + r"[\s_./-]*".join(map(re.escape, code)) + r"(?![A-Z0-9]|[-_/][A-Z0-9])"
        for location, text in (("title", title), ("leading_product_summary", lead)):
            if location != "title" and not leading_product_summary:
                continue
            if re.search(pattern, norm(text)):
                return {"mpn": part, "location": location, "text": text}
    return None


def _context_flags(result):
    title = str(result.get("title") or "")
    text = title + " " + str(result.get("snippet") or "")
    url = str(result.get("url") or "")
    flags = []
    if re.search(r"历史|史低|曾[售卖]|当年|发布价|首发价|上市价|PRICE HISTORY|HISTORICAL|LAUNCH PRICE", norm(text)):
        flags.append("historical_or_launch_price_context")
    if re.search(r"二手|闲鱼|翻新|拆机|REFURB|PRE[- ]?OWNED|\bUSED\b|OPEN[- ]?BOX", norm(text)):
        flags.append("used_or_refurbished_context")
    if re.search(r"US\s*\$|USD|美元|HK\s*\$|港币|NT\s*\$|台币|TWD|EUR|€|GBP|英镑|£|IQD|日元|JPY|SGD|AUD|INR|₹", norm(text)):
        flags.append("non_cny_currency_context")
    if re.search(r"优惠券|券后|满减|补贴|返现|COUPON|REBATE|AFTER DISCOUNT", norm(text)):
        flags.append("conditional_price_context")
    if re.search(r"缺货|售罄|停产|OUT OF STOCK|UNAVAILABLE|SOLD OUT", norm(text)):
        flags.append("availability_unknown_or_unavailable")
    host = (urlsplit(url).hostname or "").lower()
    product_page = (host == "item.jd.com" or
                    (host.endswith("pconline.com.cn") and bool(re.search(r"/product/[^?#]+\.html", url))))
    if (not product_page and
            re.search(r"评测|評測|开箱|開箱|\bREVIEW\b|YOUTUBE|/VIDEO/", norm(title + " " + url))):
        flags.append("editorial_or_review_price_context")
    host = (urlsplit(url).hostname or "").lower()
    if host.endswith(("newegg.com", "amazon.com", "amazon.co.uk", "ebay.com", "walmart.com", "bestbuy.com", "pchome.com.tw", "centralfield.com")):
        flags.append("overseas_source_context")
    return flags


def _source_brand_matches(product, title, url):
    expected = _BRAND_RESOLVER.brand(product.get("brand"))
    brand_title = re.sub(r"INTEL\s*XMP|AMD\s*EXPO|FOR\s*(?:INTEL|AMD)", " ", norm(title))
    own_brand = str(product.get("brand") or "").strip()
    # Unknown-to-the-alias-table brands such as Timetec still precede CPU/IC names.
    if own_brand and re.match(r"(?:IMAGE\s*[:：]?\s*)?" + re.escape(norm(own_brand)) + r"(?![A-Z0-9])", brand_title):
        return True, expected
    named = _BRAND_RESOLVER.brand(brand_title, from_title=True)
    if named:
        return named == expected, named
    brand = str(product.get("brand") or "").strip()
    if brand and re.search(r"(?<![A-Z0-9])" + re.escape(norm(brand)) + r"(?![A-Z0-9])", norm(title)):
        return True, brand
    official = {"gskill.com": "G.SKILL", "corsair.com": "CORSAIR", "kingston.com": "KINGSTON",
                "teamgroupinc.com": "TEAMGROUP", "lexar.com": "LEXAR", "crucial.com": "CRUCIAL",
                "biwintech.com": "BIWIN", "biwin.com": "BIWIN", "samsung.com": "SAMSUNG"}
    host = (urlsplit(url).hostname or "").lower()
    for domain, canonical in official.items():
        if host == domain or host.endswith("." + domain):
            return expected == canonical, canonical
    return None, None


def _quantity_derivation(local, source):
    if local.get("conflicts") or source.get("conflicts"):
        return None
    if local.get("ddr_generation") != source.get("ddr_generation"):
        return None
    if not local.get("per_module_capacity_gb") or local.get("per_module_capacity_gb") != source.get("per_module_capacity_gb"):
        return None
    left, right = local.get("module_count"), source.get("module_count")
    if not left or not right:
        return None
    return {"local_quantity": left, "source_quantity": right,
            "numerator": left, "denominator": right,
            "method": "same_capacity_module_pack_count_only",
            "formula": "source_total_amount / source_quantity * local_quantity",
            "evidence": {"local": local["quantity_evidence"], "source": source["quantity_evidence"],
                         "per_module_capacity_gb": local["per_module_capacity_gb"]}}


def assess_memory_storage_candidate(product, result):
    """Return identity/unit judgement for a real search result, without price I/O.

    ``acceptable`` means a reasonably matching product/pack identity. Historical,
    used, foreign currency and conditional-price flags are retained separately;
    this judgement never asserts a verified current CNY retail price.
    """
    category = product.get("category")
    if category not in ("RAM", "Storage"):
        raise ValueError("RAM or Storage product is required")
    title = str(result.get("title") or "").strip()
    snippet = str(result.get("snippet") or "").strip()
    url = str(result.get("url") or "").strip()
    raw = product.get("raw_record") or {}
    name = str(product.get("name") or "")
    reasons, unknown = [], []
    flags = _context_flags(result)
    brand_match, source_brand = _source_brand_matches(product, title, url)
    if re.match(r"AHSECK|玖合|瑾宇", norm(title)) or re.search(r"(?:芯片|颗粒|IC\b).*(?:三星|镁光)|(?:三星|镁光).*(?:芯片|颗粒)", title):
        if not (brand_match and re.match(r"三星|SAMSUNG|英睿达|CRUCIAL", norm(title))):
            reasons.append("named_chip_brand_is_not_finished_product_brand")
    if brand_match is False:
        reasons.append("finished_product_brand_mismatch")
    elif brand_match is None:
        unknown.append("finished_product_brand_not_identified_in_title")
    listing = bool(re.search(r"报价大全|价格大全|商品大全|排行榜|品牌大全|全系列|所有商品|搜索结果|选购指南|购买指南|推荐清单|\bBUYING GUIDE\b|\bBEST RAM\b", norm(title)))
    listing = listing or bool(re.search(r"/(?:b/|search(?:/|\?|$)|category/|collections/)", url))
    if re.search(r"/collections/[^/?#]+/products/[^/?#]+", url):
        listing = False
    mpn_evidence = _primary_mpn_evidence(product, title, snippet, listing)
    if mpn_evidence and brand_match is None:
        unknown = [r for r in unknown if r != "finished_product_brand_not_identified_in_title"]
    if listing:
        unknown.append("multiple_product_listing_not_single_quote")
    if category == "RAM":
        local_units = parse_memory_units(name, raw)
        source_units = parse_memory_units(title)
        local_family = memory_family(name + " " + str(product.get("series") or (raw.get("metadata") or {}).get("series") or ""))
        source_family = memory_family(title)
        local_form = memory_form(name + " " + str(raw.get("form_factor") or ""))
        source_form = memory_form(title)
        # Snippets may contain other products. Only unambiguous unit evidence is
        # usable, and a broad listing never gains identity from its snippet.
        snippet_units = parse_memory_units(snippet)
        source_location = "title"
        if (not listing and source_units["quantity_basis"] == "single_or_unknown"
                and snippet_units["quantity_basis"] == "explicit_pack" and not snippet_units["conflicts"]
                and source_units.get("total_capacity_gb") == snippet_units.get("total_capacity_gb")):
            generation = source_units.get("ddr_generation")
            source_units = snippet_units
            source_units["ddr_generation"] = generation or snippet_units.get("ddr_generation")
            source_location = "title_and_snippet"
        elif source_units["quantity_basis"] == "single_or_unknown" and (title.endswith("...") or title.endswith("…")):
            source_units["module_count"] = None
            source_units["per_module_capacity_gb"] = None
        if not listing and not snippet_units["conflicts"]:
            if not source_units.get("ddr_generation") and snippet_units.get("ddr_generation"):
                source_units["ddr_generation"] = snippet_units["ddr_generation"]
                source_location = "title_and_snippet"
            if not source_units.get("total_capacity_gb") and snippet_units.get("total_capacity_gb") and (not source_family or not memory_family(snippet) or source_family == memory_family(snippet)):
                generation = source_units.get("ddr_generation")
                source_units = snippet_units
                source_units["ddr_generation"] = generation or snippet_units.get("ddr_generation")
                source_location = "snippet"
        if mpn_evidence:
            if not source_units.get("ddr_generation"):
                source_units["ddr_generation"] = local_units.get("ddr_generation")
            if (source_units.get("module_count") is None and not source_units.get("conflicts")
                    and source_units.get("total_capacity_gb") == local_units.get("total_capacity_gb")):
                for field in ("module_count", "per_module_capacity_gb"):
                    source_units[field] = local_units[field]
                source_units["quantity_evidence"].append("exact_primary_mpn_same_total_capacity")
        if (source_units["ddr_generation"] and snippet_units["ddr_generation"]
                and source_units["ddr_generation"] != snippet_units["ddr_generation"]):
            unknown.append("snippet_contains_different_ddr_product")
        local_form = local_form or memory_form(name)
        source_form = source_form or (memory_form(snippet) if not listing else None)
        if len(set(re.findall(r"DDR[2345]", norm(title)))) > 1:
            unknown.append("title_lists_multiple_ddr_generations")
            source_units["ddr_generation"] = None
        if local_units["ddr_generation"] and source_units["ddr_generation"] and local_units["ddr_generation"] != source_units["ddr_generation"]:
            reasons.append("ddr_generation_mismatch")
        if local_form and source_form and local_form != source_form:
            reasons.append("dimm_sodimm_mismatch")
        if local_units.get("conflicts") or source_units.get("conflicts"):
            unknown.append("conflicting_pack_or_capacity_evidence")
        if (local_units.get("per_module_capacity_gb") and source_units.get("per_module_capacity_gb")
                and local_units["per_module_capacity_gb"] != source_units["per_module_capacity_gb"]):
            reasons.append("per_module_capacity_mismatch_not_quantity_scalable")
        if local_family and source_family and local_family != source_family:
            if local_family.startswith("LANCER") and source_family.startswith("LANCER"):
                pass
            elif local_family.startswith("VULCAN") and source_family.startswith("VULCAN"):
                pass
            elif local_family.rstrip("G") == source_family.rstrip("G") and local_family.startswith("D"):
                pass
            elif "FURY" in (local_family, source_family):
                unknown.append("memory_umbrella_subseries_relationship_unconfirmed")
            elif "RIPJAWS" in (local_family, source_family) and local_family.startswith("RIPJAWS") and source_family.startswith("RIPJAWS"):
                unknown.append("memory_umbrella_subseries_relationship_unconfirmed")
            elif ({local_family, source_family} & {"D300", "D300G", "D500", "D500G"}) and ({local_family, source_family} & {"ARMAX", "LANCER", "LANCERBLADE", "LANCERNEON", "NOVAKEY"}):
                unknown.append("domestic_overseas_memory_series_alias_unconfirmed")
            else:
                reasons.append("main_memory_series_mismatch")
        elif bool(local_family) != bool(source_family) and not mpn_evidence:
            unknown.append("memory_subseries_not_identified_on_both_sides")
        local_registered = bool(re.search(r"(?<![A-Z0-9])REGISTERED|RDIMM", norm(name)))
        registered_text = norm(title + " " + snippet)
        # Product specification tables can name the field while denying it:
        # "Buffered/Registered: Unbuffered" is ordinary desktop RAM.
        registered_text = re.sub(r"(?:BUFFERED\s*/\s*)?(?:REGISTERED|RDIMM|REG)\s*[:：=|]\s*(?:UNBUFFERED|NO|FALSE|NONE|否|无)(?![A-Z0-9])", " ", registered_text)
        registered_text = re.sub(r"(?<![A-Z0-9])(?:NOT\s+REGISTERED|NON[- ]?REGISTERED|UNREGISTERED)(?![A-Z0-9])", " ", registered_text)
        source_registered = bool(re.search(r"(?<![A-Z0-9])(?:REGISTERED|RDIMM|REG)(?![A-Z0-9])|服务器", registered_text))
        if local_registered != source_registered and (local_registered or source_registered):
            reasons.append("registered_server_memory_mismatch")
        a, b = memory_speed(name, raw), memory_speed(title)
        if a and b and max(a, b) / min(a, b) > 1.25:
            reasons.append("memory_speed_tier_mismatch")
        derivation = _quantity_derivation(local_units, source_units)
        if not derivation:
            unknown.append("pack_quantity_or_per_module_capacity_unresolved")
        if not local_units.get("ddr_generation") or not source_units.get("ddr_generation"):
            unknown.append("ddr_generation_unresolved")
        local_units["form_factor"] = local_form
        source_units["form_factor"] = source_form
        source_units["evidence_location"] = source_location
    else:
        local_model, source_model = storage_model(name, product.get("brand")), storage_model(title, product.get("brand"))
        local_capacity, source_capacity = storage_capacity(name, raw), storage_capacity(title)
        if mpn_evidence:
            local_model = source_model = mpn_evidence["mpn"]
            if source_capacity is None:
                source_capacity = local_capacity
        source_kind = "SSD" if re.search(r"固态|\bSSD\b|NVME", norm(title)) else "SSHD" if re.search(r"混合|HYBRID|SSHD", norm(title)) else "HDD" if re.search(r"机械|\bHDD\b", norm(title)) else None
        local_kind = raw.get("storage_type") or ("SSD" if "SSD" in norm(name) else "HDD" if "HDD" in norm(name) else None)
        local_units = {"capacity_gb": local_capacity, "storage_type": local_kind, "module_count": 1, "model": local_model}
        source_units = {"capacity_gb": source_capacity, "storage_type": source_kind, "module_count": 1, "model": source_model, "evidence_location": "title"}
        local_interface, source_interface = storage_interface(name, raw), storage_interface(title)
        local_units["interface"] = local_interface
        source_units["interface"] = source_interface
        if local_interface and source_interface and local_interface != source_interface:
            reasons.append("storage_interface_mismatch")
        if source_kind and local_kind and local_kind != source_kind:
            reasons.append("ssd_hdd_storage_type_mismatch")
        mpn_capacity_notation = bool(mpn_evidence and local_capacity and source_capacity and
                                    abs(max(float(local_capacity), float(source_capacity)) /
                                        min(float(local_capacity), float(source_capacity)) - 1.024) < 0.00001)
        if local_capacity and source_capacity and not (mpn_capacity_notation or storage_capacities_equivalent(name, title, local_capacity, source_capacity)):
            reasons.append("storage_capacity_mismatch_cannot_scale_per_gb")
        if local_model and source_model and local_model != source_model:
            reasons.append("main_storage_model_mismatch")
        elif not local_model or not source_model:
            unknown.append("main_storage_model_unresolved")
        if local_model and source_model and local_model == source_model:
            left, right = norm(name), norm(title)
            left = re.sub(r"(?<=\d)(PRO|PLUS|LITE|CORE|SE|XT)\b", r" \1", left)
            right = re.sub(r"(?<=\d)(PRO|PLUS|LITE|CORE|SE|XT)\b", r" \1", right)
            for suffix in ("PRO", "PLUS", "CORE", "LITE", "ELITE", "XT", "SE", "MINI", "MICRO"):
                if bool(re.search(r"\b" + suffix + r"\b", left)) != bool(re.search(r"\b" + suffix + r"\b", right)):
                    unknown.append("storage_performance_version_suffix_differs")
                    break
        if not local_capacity or not source_capacity:
            unknown.append("storage_capacity_unresolved")
        derivation = {"local_quantity": 1, "source_quantity": 1, "numerator": 1, "denominator": 1,
                      "method": "single_storage_device_not_per_gb", "evidence": {"local_name": name, "source_title": title}}
        if re.search(r"套装|双盘|两块|\d+块装|\d+PACK|\d+[- ]PACK", norm(title)):
            unknown.append("storage_pack_quantity_unresolved")
            source_units["module_count"] = None
            derivation = None
    verdict = "incorrect" if reasons else "needs_review" if unknown else "acceptable"
    return {"verdict": verdict, "identity_verdict": verdict,
            "reasons": list(dict.fromkeys(reasons or unknown or ["same_brand_model_and_compatible_price_units"])),
            "uncertainties": list(dict.fromkeys(unknown)), "source_brand": source_brand,
            "local_units": local_units, "source_units": source_units,
            "quantity_price_derivation": derivation if verdict == "acceptable" else None,
            "primary_mpn_evidence": mpn_evidence,
            "price_context_flags": flags,
            "verified_current_domestic_price": False,
            "current_domestic_context_clear": verdict == "acceptable" and not flags}


def memory_storage_query_group(product):
    """Safely share one search, not its final price, across local variants.

    Every recipient must still pass ``assess_memory_storage_candidate`` and use
    its own quantity multiplier. Unknown identifying facts yield a singleton.
    """
    category = product.get("category")
    if category not in ("RAM", "Storage"):
        raise ValueError("RAM or Storage product is required")
    product_id = str(product["product_id"])
    name = str(product.get("name") or "")
    raw = product.get("raw_record") or {}
    series = str(product.get("series") or (raw.get("metadata") or {}).get("series") or "")
    text = norm(name + " " + series)
    brand = _BRAND_RESOLVER.brand(product.get("brand"))
    singleton = {"group_key": "product:" + product_id, "shared_constraints": None,
                 "local_quantity": None, "is_shared_group_eligible": False,
                 "pairwise_candidate_validation_required": True}
    if not brand:
        return singleton
    if category == "RAM":
        units = parse_memory_units(name, raw)
        family = memory_family(name + " " + series)
        form = memory_form(name + " " + str(raw.get("form_factor") or ""))
        speed = memory_speed(name, raw)
        if (units["conflicts"] or not family or not form or not speed
                or not units.get("ddr_generation") or not units.get("per_module_capacity_gb")
                or not units.get("module_count")):
            return singleton
        versions = sorted(set(re.findall(r"(?<![A-Z0-9])(?:RGB|ARGB|NEO|ROYAL|CK|PRO|LPX|SL|RS|PLATINUM|TITANIUM|REGISTERED|RDIMM|CUDIMM|ECC)(?![A-Z0-9])", text)))
        constraints = {"category": category, "brand": brand, "series": family,
                       "generation": units["ddr_generation"],
                       "per_module_capacity_gb": units["per_module_capacity_gb"],
                       "speed": speed, "form_factor": form, "versions": versions,
                       "low_voltage_ddr3l": "DDR3L" in text}
        quantity = units["module_count"]
    else:
        model = storage_model(name + " " + series, product.get("brand"))
        capacity = storage_capacity(name, raw)
        kind = raw.get("storage_type")
        form = str(raw.get("form_factor") or "").strip()
        if not model or not capacity or not kind or not form:
            return singleton
        if kind in ("HDD", "SSHD"):
            # BLUE/RED/EXOS are umbrella lines; require the original exact part.
            parts = (raw.get("metadata") or {}).get("part_numbers") or []
            parts = sorted({re.sub(r"[^A-Z0-9]", "", norm(part)) for part in parts if len(str(part)) >= 6})
            if not parts:
                return singleton
            model = parts[0]
        version_text = re.sub(r"(?<=\d)(PRO|PLUS|LITE|CORE|SE|XT)\b", r" \1", text)
        versions = sorted(set(re.findall(r"(?<![A-Z0-9])(?:PRO|PLUS|EVO|QVO|CORE|ELITE|LITE|SE|XT|R2|MINI|MICRO|BLADE|STORM|MAX|G[345]|GEN[345]|SED)(?![A-Z0-9])", version_text)))
        constraints = {"category": category, "brand": brand, "model": model,
                       "capacity_gb": capacity, "storage_type": kind,
                       "form_factor": norm(form), "versions": versions,
                       "heatsink": bool(re.search(r"HEATSINK|HEAT SINK|散热片|散热马甲", text))}
        quantity = 1
    return {"group_key": json.dumps(constraints, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            "shared_constraints": constraints, "local_quantity": quantity,
            "is_shared_group_eligible": True, "pairwise_candidate_validation_required": True}


def memory_storage_query_group_key(product):
    return memory_storage_query_group(product)["group_key"]


