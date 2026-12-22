"""Offline, deliberately relaxed matching of ZOL reference prices to local products.

This module never verifies exact SKUs or changes hardware specifications. A family
reference retains the observed source product and price instead of inventing a quote.
"""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
import re
import unicodedata


BRANDS = {
    "AMD": ("AMD", "超威"), "INTEL": ("INTEL", "英特尔"),
    "NVIDIA": ("NVIDIA", "英伟达"), "ASUS": ("ASUS", "华硕"),
    "MSI": ("MSI", "微星"), "GIGABYTE": ("GIGABYTE", "技嘉"),
    "ASROCK": ("ASROCK", "华擎"), "COLORFUL": ("COLORFUL", "七彩虹"),
    "INNO3D": ("INNO3D", "映众"), "GALAX": ("GALAX", "影驰"),
    "ZOTAC": ("ZOTAC", "索泰"), "GAINWARD": ("GAINWARD", "耕升"),
    "MAXSUN": ("MAXSUN", "铭瑄"), "YESTON": ("YESTON", "盈通"),
    "SAPPHIRE": ("SAPPHIRE TECHNOLOGY", "SAPPHIRE", "蓝宝石"),
    "POWERCOLOR": ("POWERCOLOR", "撼讯"), "XFX": ("XFX", "讯景"),
    "GUNNIR": ("GUNNIR", "蓝戟"), "PALIT": ("PALIT", "同德"),
    "PNY": ("PNY", "必恩威"), "SPARKLE": ("SPARKLE", "憾讯"),
    "ACER": ("ACER", "宏碁"), "MANLI": ("MANLI", "万丽"),
    "AXGAMING": ("AXGAMING", "电竞叛客"),
    "CORSAIR": ("CORSAIR", "海盗船", "美商海盗船"),
    "KINGSTON": ("KINGSTON", "金士顿"), "G.SKILL": ("G.SKILL", "GSKILL", "芝奇"),
    "CRUCIAL": ("CRUCIAL", "英睿达", "镁光"), "SAMSUNG": ("SAMSUNG", "三星"),
    "WESTERN DIGITAL": ("WESTERN DIGITAL", "WD", "西部数据", "西数"),
    "SEAGATE": ("SEAGATE", "希捷"), "LEXAR": ("LEXAR", "雷克沙"),
    "ADATA": ("ADATA", "威刚"), "TEAMGROUP": ("TEAMGROUP", "TEAM", "十铨"),
    "PATRIOT": ("PATRIOT", "博帝"), "KIOXIA": ("KIOXIA", "铠侠"),
    "TOSHIBA": ("TOSHIBA", "东芝"), "SILICON POWER": ("SILICON POWER", "广颖电通"),
    "COOLER MASTER": ("COOLER MASTER", "酷冷至尊"),
    "THERMALTAKE": ("THERMALTAKE", "Tt", "曜越"),
    "THERMALRIGHT": ("THERMALRIGHT", "利民"), "DEEPCOOL": ("DEEPCOOL", "九州风神"),
    "BE QUIET!": ("BE QUIET!", "BE QUIET", "德商德静界"),
    "NOCTUA": ("NOCTUA", "猫头鹰"), "ARCTIC": ("ARCTIC", "北极"),
    "LIAN LI": ("LIAN LI", "LIANLI", "联力"), "NZXT": ("NZXT", "恩杰"),
    "FRACTAL DESIGN": ("FRACTAL DESIGN", "分形工艺"),
    "ANTEC": ("ANTEC", "安钛克"), "SEASONIC": ("SEASONIC", "海韵"),
    "SUPER FLOWER": ("SUPER FLOWER", "振华"), "FSP": ("FSP", "全汉"),
    "SILVERSTONE": ("SILVERSTONE", "银欣"), "MONTECH": ("MONTECH", "君主"),
    "PHANTEKS": ("PHANTEKS", "追风者"), "JONSBO": ("JONSBO", "乔思伯"),
    "ID-COOLING": ("ID-COOLING", "ID COOLING"),
}

SERIES_ALIASES = {
    "猛禽": "ROG STRIX", "电竞特工": "TUF", "魔龙": "GAMING TRIO",
    "超龙": "SUPRIM", "万图师": "VENTUS", "魔鹰": "GAMING", "猎鹰": "EAGLE",
    "风魔": "WINDFORCE", "火神": "VULCAN", "水神": "NEPTUNE", "战斧": "BATTLE AX",
    "脉动": "PULSE", "白金": "PLATINUM", "复仇者": "VENGEANCE",
    "曜夜": "TWIN X2", "映雪": "TWIN X2", "幻光戟": "TRIDENT Z RGB",
    "皇家戟": "TRIDENT Z ROYAL", "幻锋戟": "TRIDENT Z5", "固态硬盘": "SSD",
}
STOP_WORDS = set("AMD INTEL NVIDIA CPU GPU SSD HDD RAM DDR DDR3 DDR4 DDR5 GDDR5 GDDR6 GDDR7 "
                 "GEFORCE RADEON GRAPHICS VIDEO CARD MEMORY DESKTOP PROCESSOR CORE RYZEN "
                 "BOX BOXED OEM TRAY BLACK WHITE OC RGB ARGB GAMING SERIES KIT GB TB MB "
                 "MHZ MT SATA NVME PCIE PCI EXPRESS ATX MATX MINI ITX FAN COOLER CASE "
                 "POWER SUPPLY GOLD BRONZE PLATINUM MODULAR FULL SEMI WITH AND THE".split())


def norm(value):
    return unicodedata.normalize("NFKC", str(value or "")).upper().strip()


def contains(text, alias):
    alias = norm(alias)
    if alias.isascii():
        return bool(re.search(r"(?<![A-Z0-9])" + re.escape(alias) + r"(?![A-Z0-9])", text))
    return alias in text


def price_minor(row):
    """Read an observed amount; absent/range/unpriced strings remain unknown."""
    for key in ("reference_price_minor", "price_minor_units", "priceMinor"):
        if key in row:
            value = row[key]
            return value if type(value) is int and value > 0 else None
    value = str(row.get("reference_price_text") or row.get("price_cny") or "").strip()
    match = re.fullmatch(r"[¥￥]?\s*([\d,]+(?:\.\d{1,2})?)\s*(万)?\s*元?\s*起?", value)
    if not match:
        return None
    try:
        amount = Decimal(match[1].replace(",", "")) * (10000 if match[2] else 1) * 100
        return int(amount) if amount > 0 else None
    except InvalidOperation:
        return None


def cpu_model(value):
    text = norm(value).replace("锐龙", "RYZEN ").replace("酷睿", "CORE ")
    ultra = re.search(r"ULTRA\s*([3579])\s*[- ]?\s*(\d{3}[A-Z]{0,3})(?:\s+(PLUS))?", text)
    if ultra:
        return "ULTRA" + ultra[1] + "-" + ultra[2] + (" PLUS" if ultra[3] else "")
    core = re.search(r"(?<![A-Z0-9])I([3579])\s*[- ]?\s*(\d{3,5}[A-Z]{0,3})(?![A-Z0-9])", text)
    if core:
        return "I" + core[1] + "-" + core[2]
    legacy = re.search(r"(?<![A-Z0-9])(FX|A4|A6|A8|A10|A12)\s*[- ]\s*(\d{4}[A-Z]*)(?![A-Z0-9])", text)
    if legacy:
        return legacy[1] + "-" + legacy[2]
    model = re.search(r"(?<![A-Z0-9])(\d{4,5}(?:X3D2?|WX|XT|GE|GT|AF|HX|HS|[XGKTFESUH])?)(?![A-Z0-9])", text)
    if model:
        return ("PRO " if re.search(r"\bPRO\b", text[:model.start()]) else "") + model[1]
    return None


def gpu_model(value):
    text = norm(value)
    match = re.search(r"(?<![A-Z0-9])(RTX|GTX|GTS|GT|RX|ARC)\s*[- ]?\s*([AB]?\d{3,4})\s*(TI|XTX|XT|GRE|GME)?\s*(SUPER)?(?![A-Z0-9])", text)
    if match:
        return " ".join(part for part in match.groups() if part)
    arc = re.search(r"\b([AB][357]\d{2})\b", text)
    return "ARC " + arc[1] if arc else None


def capacities(value):
    return {int(Decimal(number) * (1024 if unit == "TB" else 1))
            for number, unit in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(TB|GB|G)(?!DDR|HZ|BPS|[A-Z])", norm(value))}


def tokens(value):
    text = norm(value)
    for chinese, english in SERIES_ALIASES.items():
        text = text.replace(chinese, " " + english + " ")
    text = re.sub(r"\d+(?:\.\d+)?\s*(?:TB|GB|G|W|瓦|MHZ|MT/S|MM)(?![A-Z])", " ", text)
    return {token for token in re.findall(r"[A-Z0-9]+", text)
            if token not in STOP_WORDS and len(token) >= 2}


class ReferenceMatcher:
    def __init__(self, catalog, brand_aliases=None):
        self.aliases = {key: set(map(norm, values)) | {norm(key)} for key, values in BRANDS.items()}
        for key, values in (brand_aliases or {}).items():
            if isinstance(values, str):
                values = [values]
            if isinstance(values, list):
                self.aliases.setdefault(norm(key), {norm(key)}).update(map(norm, values))
        self.index = defaultdict(list)
        for original in catalog:
            row = dict(original)
            row["reference_price_minor"] = price_minor(row)
            row["_tokens"] = tokens(row.get("name"))
            categories = row.get("categories") or [row.get("category")]
            brands = row.get("brands") or [row.get("brand") or row.get("manufacturer")]
            if isinstance(brands, str):
                brands = [brands]
            explicit = {self.brand(value) for value in brands if value}
            explicit.discard("")
            if not explicit:
                found = self.brand(row.get("name"), from_title=True)
                explicit = {found} if found else set()
            for category in categories:
                for brand in explicit:
                    self.index[(category, brand)].append(row)

    def brand(self, value, from_title=False):
        text = norm(value)
        for canonical, aliases in self.aliases.items():
            if not from_title and text in aliases:
                return canonical
        if from_title:
            # Match the first named product brand, before embedded GPU chip vendors.
            choices = [(text.find(alias), -len(alias), canonical)
                       for canonical, aliases in self.aliases.items()
                       for alias in aliases if contains(text, alias)]
            return min(choices)[2] if choices else ""
        return text

    def match(self, product):
        category = product["category"]
        brand = self.brand(product.get("brand"))
        candidates = self.index.get((category, brand), ())
        product_name = " ".join(str(product.get(key) or "") for key in ("name", "model", "variant"))
        local_tokens = tokens(product_name) - tokens(product.get("brand"))
        cpu = cpu_model(product_name) if category == "CPU" else None
        gpu = gpu_model(product_name) if category == "GPU" else None
        scored = []
        for row in candidates:
            source_name = row.get("name", "")
            source_tokens = row["_tokens"] - tokens(product.get("brand"))
            shared = local_tokens & source_tokens
            kind = "reference_candidate"
            if category == "CPU":
                if not cpu or cpu != cpu_model(source_name):
                    continue
                score, reason = 100, "same brand and complete CPU model; packaging ignored"
            elif category == "GPU":
                if not gpu or gpu != gpu_model(source_name):
                    continue
                score, reason = 80, "same board brand and GPU chip; regional series and OC may differ"
                score += min(12, len(shared) * 2)
                local_capacity, source_capacity = capacities(product_name), capacities(source_name)
                if local_capacity and source_capacity:
                    score += 5 if local_capacity & source_capacity else -8
                    if not local_capacity & source_capacity:
                        kind = "family_reference"
            else:
                # A common brand alone is insufficient; require a named model/series token.
                informative = {token for token in shared if len(token) >= 3}
                if not informative:
                    continue
                model_shared = any(any(c.isdigit() for c in token) for token in informative)
                score = 35 + min(35, len(informative) * 8) + (15 if model_shared else 0)
                reason = "same category, brand and model/series token"
                local_capacity, source_capacity = capacities(product_name), capacities(source_name)
                if local_capacity and source_capacity:
                    if local_capacity & source_capacity:
                        score += 12
                    else:
                        kind = "family_reference"
                        score -= 10
                if category == "PSU":
                    local_watts = re.search(r"(\d{3,4})\s*W\b", norm(product_name))
                    source_watts = re.search(r"(\d{3,4})\s*(?:W|瓦)\b", norm(source_name))
                    if local_watts and source_watts:
                        if local_watts[1] == source_watts[1]:
                            score += 12
                        else:
                            kind = "family_reference"
                            score -= min(15, abs(int(local_watts[1]) - int(source_watts[1])) / 100)
                score += SequenceMatcher(None, norm(product_name), norm(source_name)).ratio() * 5
                if not model_shared:
                    kind = "family_reference"
            scored.append((row["reference_price_minor"] is not None, score, str(row.get("source_id", "")), row, kind, reason))
        if not scored:
            return None, {"status": "unmatched", "reason": "no reasonable same-category/brand/model candidate"}
        _, score, _, row, kind, reason = max(scored, key=lambda item: item[:3])
        if row["reference_price_minor"] is None:
            return None, {"status": "candidate_without_price", "source_id": row.get("source_id"),
                          "source_name": row.get("name"), "source_url": row.get("source_url")}
        result = {
            "product_id": product["product_id"], "category": category, "brand": product.get("brand"),
            "source": "zol", "source_url": row["source_url"], "source_name": row["name"],
            "captured_at": row["captured_at"], "reference_price_minor": row["reference_price_minor"],
            "match_kind": kind,
            "evidence": {"catalog_source_id": row.get("source_id"), "score": round(score, 3),
                         "reason": reason, "collection_method": row.get("collection_method", "catalog"),
                         "source_evidence": row.get("evidence", {}),
                         "source_quote_date": row.get("source_quote_date")},
        }
        return result, {"status": "matched", "match_kind": kind, "source_id": row.get("source_id")}


def match_products(products, catalog, *, accepted=(), brand_aliases=None):
    """Return price observations and one status for every product, without network/DB I/O."""
    matcher = ReferenceMatcher(catalog, brand_aliases)
    approved = {}
    for row in accepted:
        key = row.get("opendb_key") or f"{row.get('category')}/{row.get('opendb_id')}"
        approved[key] = row
        if row.get("product_id"):
            approved[row["product_id"]] = row
    matches, statuses = [], []
    for product in products:
        raw = product.get("raw_record") or {}
        source_id = raw.get("opendb_id") or product.get("source_record_id")
        source = approved.get(product["product_id"]) or approved.get(f"{product['category']}/{source_id}")
        if source and price_minor(source) is not None:
            result = {
                "product_id": product["product_id"], "category": product["category"], "brand": product.get("brand"),
                "source": "zol", "source_url": source["source_url"], "source_name": source["source_name"],
                "captured_at": source["captured_at"], "reference_price_minor": price_minor(source),
                "match_kind": "reference_candidate",
                "evidence": {"catalog_source_id": source.get("source_id"), "sample_id": source.get("sample_id"),
                             "reason": "explicitly accepted prior candidate; no repeated SKU verification",
                             "acceptance_status": source.get("acceptance_status"),
                             "source_quote_date": source.get("source_quote_date"),
                             "evidence_file": source.get("evidence_file"),
                             "evidence_sha256": source.get("evidence_sha256")},
            }
            status = {"status": "matched", "match_kind": "reference_candidate", "approved_prior": True}
        else:
            result, status = matcher.match(product)
        if result:
            matches.append(result)
        statuses.append({"product_id": product["product_id"], "category": product["category"],
                         "brand": product.get("brand"), "name": product.get("name"), **status})
    return matches, statuses
