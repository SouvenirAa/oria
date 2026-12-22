"""Reject visibly unbound search prices without deleting their source evidence.

This is a scope check, not another SKU matcher or a current-offer verifier.
"""

from hashlib import sha256
import re
from urllib.parse import urlsplit

from app.infrastructure.ingestion.public_price_candidates import (
    _brand, _cpu_models, _gpu_models, _norm, extract_price_candidates,
)
from app.infrastructure.ingestion.zol_matching import BRANDS


_COLLECTION_PATH = re.compile(
    r"/c/kp/|/browse/|/cp/|/clp/|/search(?:[/.]|$)|/s/?$|/mall/active/|/p/pl(?:/|$)|/jiage/", re.I,
)
_ACCESSORY = re.compile(
    r"\b(?:replacement|spare|repair|mounting)\b.{0,45}\b(?:fans?|coolers?|heatsinks?|brackets?|backplates?|shrouds?|cables?|adapters?)\b"
    r"|\b(?:fans?|coolers?|heatsinks?|shrouds?)\b.{0,25}\breplacement\b"
    r"|(?:替换|更换|维修|替代).{0,25}(?:风扇|散热器|水冷头|背板|支架|线缆)"
    r"|(?:风扇|散热器|水冷头|背板|支架|线缆).{0,25}(?:替换|更换|维修)"
    r"|(?:适用|兼容).{0,80}(?:显卡风扇|散热风扇|CPU散热器|水冷头|散热器支架)", re.I,
)
_ACCESSORY_FOR = re.compile(
    r"\b(?:fans?|coolers?|heatsinks?|water\s*blocks?|brackets?|backplates?|shrouds?|cables?|adapters?)\s+(?:set\s+)?(?:for|compatible\s+with)\s+([^\n]{1,100})", re.I,
)
_RANGE_TAIL = re.compile(r"\s*(?:[-–—~～]|至|到)\s*(?:[¥￥$€£]|CNY|USD|EUR|GBP)?\s*\d", re.I)


def _collection_page(result):
    parsed = urlsplit(result.get("url", ""))
    host = (parsed.hostname or "").lower()
    zol_list = host == "detail.zol.com.cn" and re.fullmatch(
        r"/[^/]+/(?:s\d+|p\d+|[\d_]+)/?", parsed.path, re.I,
    )
    pconline_list = host == "diy.pconline.com.cn" and re.fullmatch(
        r"/(?:graphics|cpu)/hq/[^/]+/index(?:_\d+)?\.html", parsed.path, re.I,
    )
    zol_comparison = host == "detail.zol.com.cn" and parsed.path.startswith('/pk/')
    zol_list_view = host == "detail.zol.com.cn" and re.search(
        r"/(?:new_)?(?:pic|list)(?:_\d+)?\.html$", parsed.path, re.I,
    )
    return bool(_COLLECTION_PATH.search(parsed.path) or zol_list or pconline_list or zol_comparison or zol_list_view or re.search(
        r"商品列表|全部商品|报价大全|报价及图片大全|价格大全|价格报价行情|\bsearch results\b", result.get("title", ""), re.I,
    ))


def _validated_section(result):
    """Return the evidenced region only when its quote is a true source slice."""
    evidence = result.get("source_section_evidence") or {}
    if not result.get("derived_from_source_section") or evidence.get("parent_url") != result.get("url"):
        return None
    title_basis = evidence.get("offset_basis") == "raw_source_title_unicode_codepoints"
    raw = result.get("raw_source_title" if title_basis else "raw_source_snippet")
    digest = evidence.get("raw_title_sha256" if title_basis else "raw_snippet_sha256")
    span = evidence.get("raw_span")
    if (not isinstance(raw, str) or digest != sha256(raw.encode("utf-8")).hexdigest()
            or not isinstance(span, (list, tuple)) or len(span) != 2
            or any(type(offset) is not int for offset in span) or not 0 <= span[0] < span[1] <= len(raw)):
        return None
    if raw[span[0]:span[1]] != evidence.get("section_text") or result.get("snippet") != evidence.get("section_text"):
        return None
    region = evidence.get("primary_region_span")
    if (isinstance(region, (list, tuple)) and len(region) == 2
            and all(type(offset) is int for offset in region)
            and 0 <= region[0] <= span[0] < span[1] <= region[1] <= len(raw)):
        return raw[region[0]:region[1]]
    return raw[span[0]:span[1]]


def _matching_product_region(product, region):
    parser = {"CPU": _cpu_models, "GPU": _gpu_models}.get(product.get("category"))
    if not parser:
        return False
    local = parser(product.get("name", ""))
    if len(local) != 1 or parser(region) != local:
        return False
    local_brand = _brand(product.get("brand"))
    return (_brand(region, title=True, prefer_component_vendor=product["category"] == "GPU") == local_brand
            or bool(local_brand and re.search(r"(?<![A-Z0-9])" + re.escape(local_brand) + r"(?![A-Z0-9])", _norm(region))))


def _priced_gpu_brand(prefix):
    """Use an explicit card vendor before the priced GPU, ignoring chip vendors."""
    text, hits = _norm(prefix), []
    for brand, aliases in {**BRANDS, "EVGA": ("EVGA",)}.items():
        if brand in {"AMD", "INTEL", "NVIDIA"}:
            continue
        for alias in (brand, *aliases):
            pattern = re.escape(alias) if not alias.isascii() else r"(?<![A-Z0-9])" + re.escape(alias) + r"(?![A-Z0-9])"
            for match in re.finditer(pattern, text):
                if _gpu_models(text[match.end():]):
                    hits.append((match.start(), brand))
    return max(hits)[1] if hits else None


def _is_accessory(text):
    if _ACCESSORY.search(text):
        return True
    return any(_gpu_models(match[1]) or _cpu_models(match[1])
               or re.search(r"\b(?:GPU|CPU|processor|graphics card|video card)\b", match[1], re.I)
               for match in _ACCESSORY_FOR.finditer(text))


def assess_quote_scope(product, result):
    """Return eligibility/reasons; the caller keeps rejected candidates for audit."""
    collection = _collection_page(result)
    section = _validated_section(result)
    bound = section is not None and (not collection or _matching_product_region(product, section))
    reasons = []
    if collection and not bound:
        reasons.append("来源为目录/搜索/集合页，金额没有可验证的单品分段绑定")
    title, snippet = result.get("title", ""), result.get("snippet", "")
    text = title + "\n" + snippet
    prices = [price for price in extract_price_candidates(result) if price["is_main_price_candidate"]]
    if any(_RANGE_TAIL.match(text[price["span"][1]:]) for price in prices):
        reasons.append("来源给出价格范围，不能将区间下限自动作为单一报价")
    if product.get("category") in {"CPU", "GPU"}:
        if _is_accessory(title) or any(_is_accessory(price["context"]) for price in prices):
            reasons.append("来源报价对象明确为CPU/GPU替换配件，不能作为整件报价")
    if product.get("category") == "GPU":
        local_brand = _brand(product.get("brand"))
        for price in prices:
            prefix = text[max(0, price["span"][0] - 240):price["span"][0]].rsplit("\n", 1)[-1]
            priced_brand = _priced_gpu_brand(prefix)
            if priced_brand and local_brand and priced_brand != local_brand:
                reasons.append(f"金额前明确绑定其他成品显卡品牌：{priced_brand} / {local_brand}")
                break
    return {"eligible": not reasons, "reasons": reasons, "collection_page": collection,
            "source_section_bound": bound}
