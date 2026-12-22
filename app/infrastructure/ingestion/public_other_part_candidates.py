"""Identity and package judgement for five accessory categories.

Search evidence stays separate from monetary extraction. ``acceptable`` means
a reasonable reference candidate, never a verified current retail offer.
"""

import json
from hashlib import sha256
import re
import unicodedata
from urllib.parse import urlsplit

from app.infrastructure.ingestion.fan_price_units import (
    fan_package_quantity, fan_primary_price_excerpt, source_fan_package_quantity,
)
from app.infrastructure.ingestion.zol_matching import BRANDS, ReferenceMatcher


_CATEGORIES = {"Motherboard", "PSU", "CPUCooler", "PCCase", "CaseFan"}
_LOCAL_BRANDS = {"PC COOLER": ("PC COOLER", "PCCOOLER", "超频三")}
_BRANDS = ReferenceMatcher([], brand_aliases=_LOCAL_BRANDS)
_BRAND_SHORT_FORMS = {"FRACTAL DESIGN": ("FRACTAL",)}
_ALIASES = {
    "钢铁传奇": "STEEL LEGEND", "太极": "TAICHI", "迫击炮": "MORTAR",
    "战斧": "TOMAHAWK", "刀锋": "EDGE", "火箭筒": "BAZOOKA",
    "鬼斧": "LANCOOL", "水星": "MERCURY", "幽灵撕裂者": "WRAITH RIPPER",
    "幻镜": "SL INFINITY", "玄冰": "GAMMAXX", "北极熊": "EISBAER",
    "终结者": "TERMINATOR", "挑战者": "CHALLENGER",
    "实木": "WOOD",
}
_FAMILIES = {
    "PCCase": ("O11 DYNAMIC", "O11 VISION", "O11 AIR", "MASTERBOX", "MASTERFRAME", "MASTERCASE",
               "ELITE", "NCORE", "HAF", "PANO", "VELOX", "VAMPIRIC", "SEKIRA", "GUNGNIR",
               "PROSPECT", "SHIELD", "MAESTRO", "DARK BASE", "LIGHT BASE", "PURE BASE", "SILENT BASE", "SHADOW BASE",
               "POP", "DEFINE", "SUMMIT", "EPOCH", "NORTH", "TORRENT", "MESHIFY"),
    "CPUCooler": ("LIQUID FREEZER", "EISBAER", "RYUJIN", "RYUO", "STRIX LC", "TUF LC", "PRIME LC",
                  "CAPTAIN", "CASTLE", "GAMMAXX", "SKELETON", "MERCURY", "MYSTIQUE", "LUMEN", "CELSIUS", "KELVIN",
                  "AURAFLOW", "FROSTFLOW", "ZOOMFLOW", "PINKFLOW", "DASHFLOW", "GLACIER ONE",
                  "PEERLESS ASSASSIN", "ASSASSIN KING", "ASSASSIN SPIRIT", "ASSASSIN X", "BURST ASSASSIN",
                  "FROST COMMANDER", "FROST SPIRIT", "FROST TOWER", "PHANTOM SPIRIT", "ROYAL KNIGHT",
                  "FROZEN NOTTE", "FROZEN WARFRAME", "FROZEN VISION", "FROZEN INFINITY", "FROZEN MAGIC", "FROZEN PRISM",
                  "GRAND VISION", "HYPER VISION", "WONDER VISION", "PURE LOOP", "SILENT LOOP",
                  "DARK ROCK", "PURE ROCK", "SHADOW ROCK", "FREEZER"),
    "PSU": ("ROG STRIX", "ROG THOR", "TUF", "PRIME", "NEOECO", "HCG", "MASTERWATT", "MWE",
            "FOCUS", "VERTEX", "CORE REACTOR", "PRIME", "TOUGHPOWER GT", "TOUGHPOWER", "SMART",
            "PURE POWER", "DARK POWER", "STRAIGHT POWER", "SYSTEM POWER"),
    "CaseFan": ("SWAFAN", "TOUGHFAN", "SL INFINITY", "CL FLEX", "TL FLEX", "SL FLEX"),
}
_OPTIONAL = set("WIFI WIFI6 WIFI6E WIFI7 WIFI8 AX AX6 AC RGB ARGB PWM BLACK WHITE WH BK GRAY GREY SILVER PINK RED BLUE GREEN ORANGE SNOW REV R2 R3 R4 V2 V3 V4 V5 II III IV CSM GAMING SERIES EDITION NEO MAX".split())
_GENERIC = set("ATX MICRO MATX EATX MINI ITX ATX12V SFX SFXL FULL MID TOWER CASE CASES FAN FANS CPU COOLER COOLING LIQUID WATER AIR AIO RADIATOR PC DESKTOP COMPUTER COMPUTERS TEMPERED GLASS TG PANEL SIDE POWER SUPPLY SUPPLIES UNITS PSU FULLY SEMI NON MODULAR CERTIFIED CERTIFICATION PLUS GOLD PLATINUM TITANIUM BRONZE LED WITH AND THE FOR OF PACK PACKS KIT PCS CFM RPM DB MM GHZ MHZ PCIE PCIE5 ATX3 USB GEN CHASSIS MOTHERBOARDS MOTHERBOARD REPUBLIC GAMERS ROG".split())
_OFFICIAL_DOMAINS = {
    "asus.com": "ASUS", "asrock.com": "ASROCK", "nzxt.com": "NZXT", "lian-li.com": "LIAN LI",
    "corsair.com": "CORSAIR", "fractal-design.com": "FRACTAL DESIGN", "bequiet.com": "BE QUIET!",
    "thermalright.com": "THERMALRIGHT", "deepcool.com": "DEEPCOOL", "coolermaster.com": "COOLER MASTER",
    "msi.com": "MSI", "gigabyte.com": "GIGABYTE", "noctua.at": "NOCTUA", "arctic.de": "ARCTIC",
    "thermaltake.com": "THERMALTAKE", "thermaltakeusa.com": "THERMALTAKE",
    "darkflash.com": "DARKFLASH", "rosewill.com": "ROSEWILL",
}


def _norm(value):
    text = unicodedata.normalize("NFKC", str(value or "")).upper().replace("™", "").replace("®", "")
    for left, right in _ALIASES.items():
        text = text.replace(left, " " + right + " ")
    for left, right in (("SCHWARZ", "BLACK"), ("WEISS", "WHITE"),
                        ("VIDRIO TEMPLADO", "TEMPERED GLASS"), ("CAJA PC", "PC CASE"),
                        ("CAJA", "CASE"), ("TORRE", "TOWER"),
                        ("REVERSE BLADE", "REVERSE")):
        text = re.sub(r"\b" + re.escape(left) + r"\b", right, text)
    return text.replace("WI-FI", "WIFI").replace("NEO ECO", "NEOECO")


def _without_brand(value, brand):
    text = _norm(value)
    expected = _BRANDS.brand(brand)
    aliases = (*_LOCAL_BRANDS.get(expected, BRANDS.get(expected, (brand,))), *_BRAND_SHORT_FORMS.get(expected, ()))
    for alias in sorted({value for value in (expected, *aliases) if value}, key=len, reverse=True):
        text = text.replace(_norm(alias), " ")
    return text


def _source_brand(title, product):
    text = _norm(title)
    hits = []
    for canonical, aliases in {**BRANDS, **_LOCAL_BRANDS, "ALPHACOOL": ("ALPHACOOL", "阿尔法酷")}.items():
        for alias in (canonical, *aliases, *_BRAND_SHORT_FORMS.get(canonical, ())):
            alias = _norm(alias)
            pattern = r"(?<![A-Z0-9])" + re.escape(alias) + r"(?![A-Z0-9])" if alias.isascii() else re.escape(alias)
            match = re.search(pattern, text)
            if match:
                hits.append((match.start(), -len(alias), canonical))
    expected = _BRANDS.brand(product.get("brand"))
    component_hits = [hit for hit in hits if hit[2] not in {"AMD", "INTEL", "NVIDIA"}]
    if expected not in {"AMD", "INTEL", "NVIDIA"}:
        hits = component_hits
    if hits:
        return min(hits)[2]
    brand = _norm(product.get("brand"))
    if brand and re.search(r"(?<![A-Z0-9])" + re.escape(brand) + r"(?![A-Z0-9])", text):
        return expected
    if len(brand) >= 3 and text.startswith(brand):
        return expected
    return None


def _domain_brand(url):
    host = (urlsplit(url).hostname or "").lower()
    return next((brand for domain, brand in _OFFICIAL_DOMAINS.items()
                 if host == domain or host.endswith("." + domain)), None)


def _source_identity_title(value):
    # Chinese SEO labels commonly touch the final model letter ("Meshify C价格").
    # Remove only a recognisable label/tail, keeping the entire product prefix.
    value = re.sub(r"\s*-\s*ZOL报价\s*-\s*中关村在线\s*$", "", value, flags=re.I)
    match = re.search(r"(?:价格|报价|参数|多少钱|怎么样|太平洋电脑网|太平洋产品报价)(?=$|[ _|｜、，,：:;；?？])", value)
    text = value[:match.start()].rstrip(" _|｜") if match else value
    text = re.sub(r"\s*[|｜]\s*(?:PcComponentes\.com|Vergleiche\s+\d+\s+Angebote\s+auf\s+idealo\.[a-z]+)\s*$", "", text, flags=re.I)
    month = r"(?:Januar|Februar|März|Maerz|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember)"
    text = re.sub(r"\s+(?:ab|from)\s+[\d.,]+\s*(?:€|EUR|USD|\$|£)(?:\s*\(" + month + r"\s+\d{4}(?:\s+Preise)?\))?\s*$", "", text, flags=re.I)
    return text


def _category(title, url):
    path = urlsplit(url).path.lower()
    host = (urlsplit(url).hostname or "").lower()
    if (host == "pconline.com.cn" or host.endswith(".pconline.com.cn")) and "/product/case/" in path:
        return "PCCase"
    for segment, category in (("/motherboard/", "Motherboard"), ("/power/", "PSU"), ("/case/", "PCCase")):
        if segment in path and (urlsplit(url).hostname or "").endswith("zol.com.cn"):
            return category
    text = _norm(title)
    if re.search(r"水冷|风冷散热器|CPU\s*散热器|\b(?:LIQUID|WATER|AIO|HEATSINK|HEAT SINK)\b|\bNH[- ]", text):
        return "CPUCooler"
    if re.search(r"机箱风扇|散热风扇|\b(?:FAN|FANS|SICKLEFLOW|SWAFAN|TOUGHFAN)\b|\bNF[- ]", text):
        return "CaseFan"
    if re.search(r"主板|\bMOTHERBOARD\b", text):
        return "Motherboard"
    if re.search(r"电源|\bPSU\b|\bPOWER SUPPLY\b", text):
        return "PSU"
    if re.search(r"机箱|\b(?:PC CASE|COMPUTER CASE|CHASSIS)\b", text):
        return "PCCase"
    return None


def _board(value, brand):
    text = _without_brand(value, brand)
    text = re.sub(r"(PRIME|STRIX|TUF|ROG)(?=[ABHXZQ]\d)", r"\1 ", text)
    text = re.sub(r"([A-Z])D([45])\b", r"\1 D\2", text)
    text = re.sub(r"\bMARK\s+(\d)\b", r"MARK\1", text)
    text = text.split("主板", 1)[0]
    text = re.sub(r"\bGA-", "", text)
    text = re.sub(r"\(\s*REV\.?\s*[\d.X]+\s*\)", " ", text)
    text = re.sub(r"\bLGA\s*\d+(?:-\d+)?\b|\b(?:AM[12345]|FM[12]|STRX?[45])\+?\b", " ", text)
    text = re.split(r"\b(?:SUPPORTS|SUPPORT|DDR[345]\b|SATA|PCIE)", text)[0]
    text = re.sub(r"\b((?:AB|[ABHXZQ])\d{2,3})\s+([MI])(?=\b|[-/])", r"\1\2", text)
    chips = re.findall(r"(?<![A-Z0-9])((?:TRX|WRX)\d{2,3}|AB\d{3}[MIE]?|[ABHXZQ]\d{2,3}[A-Z]{0,2})(?!\d)", text)
    chip = chips[-1] if chips else None
    for value in chips:
        text = text.replace(value, " ")
    words = set(re.findall(r"[A-Z]+[A-Z0-9]*|\d+[A-Z]*", text))
    return chip, sorted(words - _GENERIC - _OPTIONAL - {"AMD", "INTEL", "ROG", "CHIP", "CHIPSET", "SET", "MOTHERBOARD", "0", "1", "2", "3", "6", "6E", "7"})


def _models(value, brand):
    text = _without_brand(value, brand)
    # Ignore marked amounts, without interpreting their value or currency.
    text = re.sub(r"[¥￥$£€]\s*[\d,.]+|[\d,.]+\s*(?:元|人民币|USD|CNY|RMB)(?![A-Z])", " ", text)
    text = re.sub(r"\b80\s*(?:\+|PLUS\b)", " ", text)
    text = re.sub(r"\b(?:19|20)\d{2}\b|\b\d+(?:\.\d+)?\s*(?:MM|CM|CFM|RPM|DB|W|WATTS?)\b", " ", text)
    text = re.sub(r"(?<![A-Z0-9])([A-Z]{1,6})[- ]+(\d{2,4})(?![A-Z0-9])", r"\1\2", text)
    text = re.sub(r"\bPH[- ]?F120M25\b", "M25", text)
    words = set(re.findall(r"[A-Z0-9]+", text)) - _GENERIC - _OPTIONAL
    if "DEFINE" in text:
        words.update(re.findall(r"\bR[234567]\b", text))
    codes = {re.sub(r"(?<=\d)W$", "", word) for word in words if re.search(r"[A-Z]", word) and re.search(r"\d", word)
             and not re.fullmatch(r"(?:ATX|PCIE|GEN)\d+|V[1-5]|[GXR]\d|\d+(?:V|F|PIN|IN1)", word)}
    if "DEFINE" in text:
        codes.update(re.findall(r"\bR[234567]\b", text))
    numbers = {word for word in words if word.isdigit() and 10 <= int(word) <= 2000}
    return sorted(codes), sorted(numbers)


def _family(value, category):
    text = _norm(value).replace("O11D", "O11 DYNAMIC")
    for family in sorted(_FAMILIES.get(category, ()), key=len, reverse=True):
        if family in text:
            return family
    return None


def _distinctive_words(value, brand):
    text = _without_brand(value, brand)
    return set(re.findall(r"[A-Z]{3,}", text)) - _GENERIC - _OPTIONAL - {"PRO", "ELITE", "HIGH", "SILENT", "INCLUDE", "INCLUDED", "PERFORMANCE", "FLOW", "CHALK", "SOLID", "ALUMINUM", "STEEL", "LIGHT", "TINT", "BLACKOUT"}


def _reference_series_words(value, brand):
    text = _without_brand(value, brand)
    text = re.split(r"\b(?:WITH|SUPPORTS|SUPPORT)\b", text)[0]
    text = re.sub(r"\bFLUID DYNAMIC BEARING\b", " ", text)
    words = _distinctive_words(text, brand) - {"PREMIUM", "CERTIFICATE", "FLEXIBLE", "RANGE", "WIDE", "WIRES", "ULTRAFLEX", "DESIGN", "FRONT", "TYPE"}
    words.update(set(re.findall(r"\b(?:GX|PX|GM|GC|GF|GT|GQ|BQ|BR|CX|RM|RMX|VS|TX|SF)\b", text)))
    return words


def _case_variants(value, family):
    text = _norm(value)
    text = re.sub(r"\bMINI[- ](?:ITX|TOWER)\b", " ", text)
    structural = set(re.findall(r"\b(?:MINI|XL|COMPACT|CURVE|MAX)\b", text))
    if re.search(r"(?<![A-Z0-9])B4(?![A-Z0-9])", text):
        structural.update(re.findall(r"\b(?:AERODECK|MESH|WOOD)\b", text))
    if family == "POP":
        structural.update(re.findall(r"\b(?:AIR|VISION|SILENT)\b", text))
    if family == "DEFINE":
        match = re.search(r"\bDEFINE\s+(ONE|S2?|C|[1-9]|R[1-9])\b", text)
        if match:
            structural.add("DEFINE_" + match[1])
    if family == "MESHIFY":
        match = re.search(r"\bMESHIFY\s+([1-9]|C|S[1-9])\b", text)
        if match:
            structural.add("MESHIFY_" + match[1])
    return structural


def _watts(value):
    text = _norm(value)
    explicit = re.findall(r"(?<!\d)(\d{3,4})\s*(?:W\b|瓦)", text)
    if explicit:
        return sorted({int(number) for number in explicit})
    codes = re.findall(r"(?:RM|HX|CX|CV|SF|AX|TX|VS|CS|HCG|VP|GX|PX|GC|GM|GP|A|AI|V|G|C|E|DQ|PN|PL|PM|PQ|PF)[- ]?(\d{3,4})[A-Z]*", text)
    return sorted({int(number) for number in codes})


def _cooler_technology(value, family, raw=None):
    raw = raw or {}
    if type(raw.get("water_cooled")) is bool:
        return "water" if raw["water_cooled"] else "air"
    text = _norm(value)
    if re.search(r"水冷|\b(?:AIO|WATER|LIQUID)\b", text) or family in {
        "EISBAER", "LIQUID FREEZER", "RYUJIN", "RYUO", "STRIX LC", "TUF LC", "PRIME LC",
        "AURAFLOW", "FROSTFLOW", "ZOOMFLOW", "PINKFLOW", "DASHFLOW", "GLACIER ONE",
        "FROZEN NOTTE", "FROZEN WARFRAME", "FROZEN VISION", "FROZEN INFINITY", "FROZEN MAGIC", "FROZEN PRISM",
        "PURE LOOP", "SILENT LOOP", "LUMEN", "CELSIUS", "KELVIN", "MYSTIQUE",
    }:
        return "water"
    if re.search(r"风冷|\b(?:HEATSINK|HEATPIPE|NH[- ])", text) or family in {
        "FREEZER", "DARK ROCK", "PURE ROCK", "SHADOW ROCK", "PEERLESS ASSASSIN", "ASSASSIN KING",
        "ASSASSIN SPIRIT", "ASSASSIN X", "BURST ASSASSIN", "FROST COMMANDER", "FROST SPIRIT",
        "FROST TOWER", "PHANTOM SPIRIT", "ROYAL KNIGHT",
    }:
        return "air"
    return None


def _radiator_sizes(value):
    text = _norm(value)
    text = re.sub(r"[¥￥$£€]\s*[\d,.]+|[\d,.]+\s*(?:元|人民币|USD|CNY|RMB)(?![A-Z])", " ", text)
    return {int(size) for size in re.findall(r"(?<!\d)(120|140|240|280|360|420|480)(?!\d)", text)}


def _fan_derivation(product, title, result=None):
    raw = product.get("raw_record") or {}
    local = fan_package_quantity(product.get("name"), structured_quantity=raw.get("quantity"))
    unit_text = title
    parsed = urlsplit((result or {}).get("url", ""))
    single_product = ((parsed.hostname in {"idealo.de", "www.idealo.de"} and re.fullmatch(r"/preisvergleich/OffersOfProduct/\d+_-[^/]+\.html", parsed.path))
                      or (parsed.hostname in {"geizhals.de", "www.geizhals.de"} and re.fullmatch(r"/[^/]+-a\d+\.html", parsed.path)))
    path_packs = re.findall(r"(?:^|[-_/])(\d{1,2})-?pack(?=[-_./]|$)", parsed.path, flags=re.I)
    snippet_units = fan_package_quantity((result or {}).get("snippet", ""))
    corroborated_product_page = (re.fullmatch(r"/products/[^/]+/(?:\d+/)?", parsed.path)
                                 and snippet_units["quantity_status"] == "explicit"
                                 and {int(value) for value in path_packs} == {snippet_units["quantity"]})
    url_packs = path_packs if single_product or corroborated_product_page else []
    if url_packs:
        unit_text += " " + " ".join(count + "-Pack" for count in url_packs)
    source = source_fan_package_quantity(unit_text, result)
    if url_packs:
        source["explicit_product_url_package_evidence"] = {"url": parsed.geturl(), "quantities": [int(count) for count in url_packs]}
    if local["quantity"] is None or source["quantity"] is None:
        return None, local, source
    a, b = local["quantity"], source["quantity"]
    return {"local_quantity": a, "source_quantity": b, "numerator": a, "denominator": b,
            "ratio_numerator": a, "ratio_denominator": b,
            "method": "fan_package_quantity_scaling", "formula": "source_total_amount / source_quantity * local_quantity",
            "price_nature": "derived_package_average_reference" if a != b else "observed_same_quantity_reference",
            "independent_single_fan_offer_verified": False,
            "controller_and_accessories": "included_in_package_average_no_deduction",
            "evidence": {"local": local, "source": source}}, local, source


def assess_other_part_candidate(product, result):
    """Assess a grounded search result's identity; do not read/accept its amount."""
    category = product.get("category")
    if category not in _CATEGORIES:
        raise ValueError("one of Motherboard/PSU/CPUCooler/PCCase/CaseFan is required")
    raw_title, snippet = str(result.get("title") or ""), str(result.get("snippet") or "")
    title = _source_identity_title(raw_title)
    name, brand = str(product.get("name") or ""), product.get("brand")
    raw = product.get("raw_record") or {}
    expected = _BRANDS.brand(brand)
    title_brand, domain_brand = _source_brand(title, product), _domain_brand(str(result.get("url") or ""))
    source_brand = title_brand or domain_brand
    source_category = _category(title, str(result.get("url") or ""))
    if (category == "CaseFan" and source_category is None
            and re.search(r"(?m)^适用配件[:：]\s*CPU\b", _norm(snippet))
            and re.search(r"(?m)^散热器种类[:：]\s*水冷散热器", _norm(snippet))):
        source_category = "CPUCooler"
    comparison_section = result.get("source_section_evidence") or {}
    comparison_raw = str(result.get("raw_source_snippet") or "")
    if (category == "CaseFan" and source_category is None
            and result.get("derived_from_source_section")
            and result.get("source_section_kind") == "single_product_comparison_min"
            and comparison_section.get("parent_url") == result.get("url")
            and sha256(str(result.get("raw_source_title") or "").encode("utf-8")).hexdigest() == comparison_section.get("raw_title_sha256")
            and sha256(comparison_raw.encode("utf-8")).hexdigest() == comparison_section.get("raw_snippet_sha256")):
        primary = re.split(r"\n(?:Anbieter\b|##)", comparison_raw, maxsplit=1)[0]
        if (re.search(r"(?m)^Kühlkörper\s*\nCPU\b", primary)
                and re.search(r"(?m)^Radiator\s*\n\d{3}mm\s*\(Radiatorklasse\)", primary)
                and re.search(r"(?m)^Pumpe\s*\n\d+(?:\.\d+)?V\b", primary)):
            source_category = "CPUCooler"
    comparisons = {"local_brand": expected, "source_brand": source_brand,
                   "source_title_raw": raw_title, "source_title_identity_text": title,
                   "source_brand_evidence": "title" if title_brand else "official_domain" if domain_brand else None,
                   "local_category": category, "source_category": source_category}
    errors, unknown, reasons = [], [], []
    if source_brand and source_brand != expected:
        errors.append("finished_product_brand_mismatch")
    elif not source_brand:
        unknown.append("finished_product_brand_not_identified_in_title")
    if source_category and source_category != category:
        errors.append("component_category_mismatch")
    if category == "CaseFan":
        primary_excerpt = fan_primary_price_excerpt(result)
        title_family = _family(title, category)
        excerpt_family = _family(primary_excerpt["text"], category) if primary_excerpt else None
        if title_family in {"CL FLEX", "TL FLEX", "SL FLEX"} and excerpt_family and title_family != excerpt_family:
            errors.append("primary_priced_fan_family_conflicts_with_title")
            comparisons["primary_priced_fan_family"] = excerpt_family
            comparisons["primary_priced_fan_excerpt"] = primary_excerpt
    listing = bool(re.search(r"报价大全|价格大全|商品大全|排行榜|搜索结果|全系列|选购指南|购买指南|BUYING GUIDE", _norm(title)))
    if listing:
        unknown.append("multiple_product_listing_not_single_product")
    if re.search(r"板\s*U|主板套装|CPU套装|整机|MOTHERBOARD\s+BUNDLE|[+＋].*(?:机箱|主板|电源|H\d{3}I|\d{4}D)|\bW/\s*\d+\s*W\s*POWER SUPPLY", _norm(title)):
        unknown.append("cross_component_bundle_needs_individual_price")
    if re.search(r"安装支架|安装扣具|CPU支架|AM[345].*支架|LGA\d+.*扣具", _norm(title)) and category == "CPUCooler" and not source_category:
        errors.append("mounting_accessory_is_not_complete_cpu_cooler")
    if category == "Motherboard":
        lc, lt = _board(name, brand)
        sc, st = _board(title, brand)
        comparisons.update(local_chipset_model=lc, source_chipset_model=sc,
                           local_identity_tokens=lt, source_identity_tokens=st)
        local_ddr = {a or b for a, b in re.findall(r"\bDDR([345])\b|\bD([345])\b", _norm(name))}
        source_ddr = {a or b for a, b in re.findall(r"\bDDR([345])\b|\bD([345])\b", _norm(title))}
        comparisons.update(local_ddr=sorted(local_ddr), source_ddr=sorted(source_ddr))
        mentions = sorted(set(re.findall(r"(?<![A-Z0-9])((?:TRX|WRX|AB|[ABHXZQ])\d{2,3})", _norm(title))))
        comparisons["source_chipset_family_mentions"] = mentions
        if len(mentions) > 1:
            unknown.append("multiple_motherboard_chipsets_in_title")
        if lc and sc and lc != sc:
            errors.append("motherboard_chipset_or_board_model_mismatch")
        elif not lc or not sc:
            unknown.append("motherboard_main_model_unresolved")
        elif lt == st and lt:
            reasons.append("same_motherboard_main_model_minor_name_variants_ignored")
        elif set(lt) & set(st) and (set(lt) ^ set(st)) <= {"PHANTOM", "PG", "LITE", "ULTIMATE", "AORUS", "FATAL1TY"}:
            reasons.append("same_motherboard_main_series_with_optional_family_prefix")
        elif lt and st:
            errors.append("motherboard_named_submodel_mismatch")
        else:
            unknown.append("same_chipset_alone_does_not_identify_board_submodel")
        if local_ddr and source_ddr and local_ddr.isdisjoint(source_ddr):
            errors.append("motherboard_ddr_generation_mismatch")
    else:
        lc, ln = _models(name, brand)
        sc, sn = _models(title, brand)
        lf, sf = _family(name, category), _family(title, category)
        comparisons.update(local_model_codes=lc, source_model_codes=sc,
                           local_numeric_models=ln, source_numeric_models=sn,
                           local_named_family=lf, source_named_family=sf)
        local_prefixes = {re.match(r"[A-Z]+", code)[0] for code in lc if re.match(r"[A-Z]+", code)}
        for prefix in local_prefixes:
            alternatives = {match[1] for code in sc if (match := re.fullmatch(re.escape(prefix) + r"(\d+)[A-Z0-9]*", code))}
            if len(alternatives) > 1:
                unknown.append("multiple_main_models_in_source_title")
                break
        if lf and sf and lf != sf:
            errors.append("main_named_product_family_mismatch")
        if category in {"CPUCooler", "PCCase", "CaseFan"} and ln and sn and set(ln).isdisjoint(sn):
            errors.append("main_named_product_numeric_model_mismatch")
        shared = set(lc) & set(sc)
        if category == "CPUCooler" and "ALPHA2" in shared:
            local_primary = {code for code in lc if re.fullmatch(r"A\d{2}", code)}
            source_primary = {code for code in sc if re.fullmatch(r"A\d{2}", code)}
            if local_primary and source_primary and local_primary.isdisjoint(source_primary):
                errors.append("alpha2_primary_cooler_model_mismatch")
        mpn_shared = set()
        if category == "PCCase" and not shared:
            part_numbers = (raw.get("metadata") or {}).get("part_numbers") or []
            mpn_codes, _ = _models(" ".join(str(value) for value in part_numbers), brand)
            mpn_shared = set(mpn_codes) & set(sc)
            # These observed packaging suffixes occur on unrelated Cooler Master cases.
            mpn_shared -= {"KKN1", "S00"}
            comparisons["shared_stored_mpn_model_codes"] = sorted(mpn_shared)
        common_words = _distinctive_words(name, brand) & _distinctive_words(title, brand)
        comparisons["common_distinctive_name_words"] = sorted(common_words)
        local_series = _reference_series_words(name, brand)
        source_series = _reference_series_words(title, brand)
        comparisons.update(local_primary_series_words=sorted(local_series), source_primary_series_words=sorted(source_series))
        if not mpn_shared:
            if local_series and source_series and local_series.isdisjoint(source_series):
                unknown.append("primary_named_series_conflicts_despite_shared_secondary_model_code")
            elif not shared and local_series != source_series:
                unknown.append("primary_named_series_not_equivalent_after_minor_variant_normalization")
        if category == "CPUCooler" and common_words == {"FROZEN"} and not (lf and lf == sf):
            unknown.append("shared_frozen_prefix_does_not_identify_cooler_series")
        if category == "PCCase":
            lv, sv = _case_variants(name, lf), _case_variants(title, sf)
            comparisons.update(local_case_structural_variants=sorted(lv), source_case_structural_variants=sorted(sv))
            if lv and sv and lv != sv:
                errors.append("case_structural_or_named_generation_variant_mismatch")
            elif lv != sv:
                unknown.append("case_structural_or_named_generation_variant_unresolved")
            if "无风扇" in title and re.search(r"\bRGB\b", _norm(name)):
                unknown.append("case_included_fan_bundle_mismatch")
            if re.search(r"(?<![A-Z0-9])H[125679]\d?(?![A-Z0-9])", _norm(name)) and expected == "NZXT":
                local_line = set(re.findall(r"\b(?:ELITE|FLOW)\b", _norm(name)))
                source_line = set(re.findall(r"\b(?:ELITE|FLOW)\b", _norm(title)))
                comparisons.update(local_nzxt_case_line=sorted(local_line), source_nzxt_case_line=sorted(source_line))
                if local_line and source_line and local_line.isdisjoint(source_line):
                    errors.append("case_elite_and_flow_product_line_mismatch")
        if shared:
            reasons.append("same_brand_and_main_alphanumeric_model")
        elif mpn_shared:
            reasons.append("source_main_model_matches_stored_local_part_number_family")
        elif lc and sc:
            errors.append("main_alphanumeric_model_mismatch")
        elif lf and lf == sf and set(ln) & set(sn):
            reasons.append("same_named_family_and_numeric_model")
        elif category == "CaseFan" and lf == sf and lf in {"CL FLEX", "TL FLEX", "SL FLEX"}:
            reasons.append("same_precise_named_fan_series_subject_to_size_and_quantity_checks")
        elif common_words and not lc and not sc:
            local_small = re.findall(r"\b\d\b", _without_brand(name, brand))
            source_small = re.findall(r"\b\d\b", _without_brand(title, brand))
            comparisons.update(local_small_numeric_model=local_small, source_small_numeric_model=source_small)
            if local_small and source_small and set(local_small).isdisjoint(source_small):
                errors.append("named_product_generation_number_mismatch")
            elif any(len(word) >= 5 for word in common_words) or (set(local_small) & set(source_small)):
                reasons.append("same_distinctive_named_model_with_minor_color_or_marketing_suffix")
            elif category == "PSU" and common_words:
                reasons.append("same_named_power_supply_series_subject_to_wattage_check")
            else:
                unknown.append("main_product_model_not_sufficiently_identified")
        else:
            unknown.append("main_product_model_not_sufficiently_identified")
        if category == "PSU":
            local_watts = [raw["wattage"]] if type(raw.get("wattage")) is int and raw["wattage"] > 0 else _watts(name)
            source_watts = _watts(title)
            comparisons.update(local_wattage=local_watts, source_wattage=source_watts)
            if len(source_watts) > 1:
                unknown.append("multiple_psu_wattages_in_title")
            elif local_watts and source_watts and set(local_watts).isdisjoint(source_watts):
                errors.append("psu_rated_wattage_mismatch")
            elif not source_watts:
                unknown.append("source_psu_wattage_unresolved")
            for marker in ("SFX", "SHIFT"):
                if (marker in _norm(name)) != (marker in _norm(title)):
                    unknown.append("psu_form_factor_or_connector_version_needs_confirmation")
        if category == "CPUCooler":
            local_type, source_type = _cooler_technology(name, lf, raw), _cooler_technology(title, sf)
            comparisons.update(local_cooling_technology=local_type, source_cooling_technology=source_type)
            if local_type and source_type and local_type != source_type:
                errors.append("cpu_cooler_air_and_water_technology_mismatch")
            local_freezer = re.search(r"\bFREEZER\s+(\d+)\b", _norm(name))
            source_freezer = re.search(r"\bFREEZER\s+(\d+)\b", _norm(title))
            if local_freezer and source_freezer and local_freezer[1] != source_freezer[1]:
                errors.append("cpu_cooler_freezer_primary_number_mismatch")
                comparisons.update(local_freezer_primary_number=local_freezer[1], source_freezer_primary_number=source_freezer[1])
            local_shadow = re.search(r"\bSHADOW ROCK\s+(LP|\d+)\b", _norm(name))
            source_shadow = re.search(r"\bSHADOW ROCK\s+(LP|\d+)\b", _norm(title))
            if local_shadow and source_shadow and (local_shadow[1] == "LP") != (source_shadow[1] == "LP"):
                errors.append("cpu_cooler_shadow_rock_low_profile_and_tower_mismatch")
                comparisons.update(local_shadow_rock_model=local_shadow[1], source_shadow_rock_model=source_shadow[1])
            if local_type == "water" or source_type == "water":
                local_sizes = ({raw["radiator_size"]} if type(raw.get("radiator_size")) is int and raw["radiator_size"] > 0
                               else _radiator_sizes(name))
                source_sizes = _radiator_sizes(title)
                comparisons.update(local_radiator_size_mm=sorted(local_sizes), source_radiator_sizes_mm=sorted(source_sizes))
                if local_sizes and source_sizes and local_sizes.isdisjoint(source_sizes):
                    errors.append("cpu_cooler_radiator_size_mismatch")
                elif len(source_sizes) > 1:
                    unknown.append("multiple_cpu_cooler_radiator_sizes_in_title")
                elif local_sizes and not source_sizes and not shared:
                    unknown.append("source_cpu_cooler_radiator_size_unresolved")
            if bool(re.search(r"\bDIGITAL\b|数显", _norm(name))) != bool(re.search(r"\bDIGITAL\b|数显", _norm(title))):
                unknown.append("digital_display_cooler_variant_needs_confirmation")
        if category == "CaseFan":
            local_volts = set(re.findall(r"(?<![A-Z0-9])(\d{1,2})\s*V(?![A-Z0-9])", _norm(name)))
            source_volts = set(re.findall(r"(?<![A-Z0-9])(\d{1,2})\s*V(?![A-Z0-9])", _norm(title)))
            source_volts.update(re.findall(
                r"(?:电源参数|额定电压|工作电压|供电电压)\s*[:：|]?\s*(\d{1,2})\s*V(?![A-Z0-9])", _norm(snippet),
            ))
            comparisons.update(local_fan_voltage_v=sorted(local_volts), source_fan_voltage_v=sorted(source_volts))
            if local_volts and source_volts and local_volts.isdisjoint(source_volts):
                errors.append("fan_explicit_operating_voltage_mismatch")
            local_mm = raw.get("size")
            remote_mm = {int(mm) for mm in re.findall(r"(?<!\d)(\d{2,3})\s*MM\b", _norm(title))}
            remote_mm.update(int(float(cm) * 10) for cm in re.findall(r"(?<!\d)(\d{1,2}(?:\.\d+)?)\s*CM\b", _norm(title)))
            for width, height in re.findall(r"(?m)^(?:风扇尺寸|风扇大小)[:：]\s*(\d{2,3})\s*[X×*]\s*(\d{2,3})", _norm(snippet)):
                if width == height:
                    remote_mm.add(int(width))
            comparisons.update(local_fan_size_mm=local_mm, source_fan_sizes_mm=sorted(remote_mm))
            if local_mm and len(remote_mm) == 1 and local_mm not in remote_mm:
                errors.append("fan_physical_size_mismatch")
            for marker in ("MAX", "SLIM"):
                if bool(re.search(r"\b" + marker + r"\b", _norm(name))) != bool(re.search(r"\b" + marker + r"\b", _norm(title))):
                    unknown.append("fan_important_performance_or_slim_variant_needs_confirmation")
        if category in {"CaseFan", "CPUCooler", "PCCase"} and ("LCD" in _norm(name)) != ("LCD" in _norm(title)):
            unknown.append("lcd_or_non_lcd_important_variant_needs_confirmation")
    if category == "CaseFan":
        adjustment, local_units, source_units = _fan_derivation(product, title, result)
        comparisons.update(local_units=local_units, source_units=source_units)
        if adjustment is None:
            unknown.append("fan_package_quantity_unresolved_or_conflicting")
    else:
        adjustment = {"local_quantity": 1, "source_quantity": 1, "numerator": 1, "denominator": 1,
                      "method": "one_complete_component_no_fan_division",
                      "formula": "source_total_amount", "evidence": {"local_name": name, "source_title": title}}
    if not listing and snippet:
        snippet_brand = _source_brand(snippet, product)
        comparisons["snippet_brand"] = snippet_brand
        # A mixed search excerpt must not override an otherwise explicit title.
        if snippet_brand and source_brand and snippet_brand != source_brand and not title_brand:
            unknown.append("search_excerpt_mentions_another_finished_product_brand")
    verdict = "incorrect" if errors else "needs_review" if unknown else "acceptable"
    return {"identity_verdict": verdict, "verdict": verdict,
            "reasons": list(dict.fromkeys(errors + unknown + reasons)),
            "comparisons": comparisons, "uncertainties": list(dict.fromkeys(unknown)),
            "quantity_adjustment": adjustment if verdict == "acceptable" else None,
            "quantity_price_derivation": adjustment if verdict == "acceptable" else None,
            "is_current_price_verified": False, "is_final_price_accepted": False,
            "evidence_kind": "search_index_reference"}


def other_part_query_group_key(product):
    """Share searches only for color/pack variants with retained identity guards.

    The key authorizes sharing query evidence, not copying an accepted price.
    Each member still requires its own identity judgement and quantity ratio.
    """
    category, name = product.get("category"), str(product.get("name") or "")
    isolated = "other-parts-query-v1:product:" + str(product.get("product_id"))
    if category not in {"CaseFan", "PCCase"}:
        return isolated
    brand = _BRANDS.brand(product.get("brand"))
    if not brand:
        return isolated
    text = _without_brand(name, product.get("brand"))
    codes, _ = _models(name, product.get("brand"))
    if not brand or not codes:
        return isolated
    text = re.sub(r"\b(?:BLACK|WHITE|WH|BK|GRAY|GREY|SILVER|BLUE|RED|GREEN|PINK|ORANGE|YELLOW|BROWN|CHALK|SNOW)\b", " ", text)
    text = re.sub(r"\b\d+(?:\.\d+)?\s*(?:CFM|RPM|DB)\b", " ", text)
    raw = product.get("raw_record") or {}
    size = None
    if category == "CaseFan":
        units = fan_package_quantity(name, structured_quantity=raw.get("quantity"))
        if units["quantity"] is None or units["sellable_unit"] != "fan_package":
            return isolated
        size = raw.get("size")
        if type(size) not in (int, float) or size <= 0:
            return isolated
        text = re.sub(r"\b(?:PACK\s+OF\s+\d+|\d+\s*[- ]?PACKS?|\d+\s*PCS\s*PACK|TWIN\s+PACK|TRIPLE\s+PACK)\b|[*×]\d+", " ", text)
        text = re.sub(r"\b\d+(?:\.\d+)?\s*MM\b", " ", text)
    else:
        if re.search(r"\b(?:WITH|W/)\b.*(?:\bPSU\b|POWER SUPPLY|\d{3,4}\s*W\b)|[+＋].*(?:电源|水冷)|\bBUNDLE\b", text):
            return isolated
        text = re.split(r"\b(?:WITH|FRONT|USB|DIMENSIONS)\b", text)[0]
        text = re.sub(r"\b(?:ATX|MICRO|MATX|EATX|ITX|FULL|MID|TOWER|TEMPERED|GLASS|SIDE|PANEL|CASE|COMPUTER|PC)\b", " ", text)
    identity = " ".join(re.findall(r"[A-Z0-9]+", text))
    return "other-parts-query-v1:" + json.dumps([category, brand, size, identity], ensure_ascii=False, separators=(",", ":"))
