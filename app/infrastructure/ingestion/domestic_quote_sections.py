"""Bind explicit single-product quote captions to a domestic detail-page title.

Derived snippets remain search-index evidence, not an HTTP detail verification.
Supported forms are PConline single-product _price.html and observed ZOL CPU
overview pages with a matching primary heading and labelled reference quote.
"""

from hashlib import sha256
import re
import unicodedata
from urllib.parse import urlsplit

from app.infrastructure.ingestion.public_price_candidates import (
    _cpu_models,
    _gpu_models,
    extract_price_candidates,
)
from app.infrastructure.ingestion.public_memory_price_candidates import assess_memory_storage_candidate
from app.infrastructure.ingestion.public_other_part_candidates import assess_other_part_candidate


_NUMBER = r"\d+(?:,\d{3})*(?:\.\d{1,2})?"
_MONEY = rf"(?:[￥¥]\s*{_NUMBER}\s*元?|{_NUMBER}\s*元)"
_LABEL = r"(?:行货价格|参考报价|参考价格|参考价)"
_QUOTES = (
    re.compile(rf"{_MONEY}\s*[（(]\s*{_LABEL}\s*[）)]"),
    re.compile(rf"{_LABEL}\s*[:：]?\s*{_MONEY}"),
)
_RECOMMENDATION = re.compile(r"猜你喜欢|您可能感兴趣|推荐商品|其它商品|其他商品|小伙伴还看了|###\s*(?:电商报价|经销商)|在售电商")
_NAVIGATION = {"概览", "参数", "报价", "点评", "图片", "评测导购", "竞品对比"}
_ZOL_CPU_REFERENCE = re.compile(rf"参考报价\s*[:：]?\s*{_MONEY}")
_ZOL_CPU_BOUNDARY = re.compile(
    r"(?m)^\s*(?:#{1,6}\s*)?(?:商家报价|配置参数|详细参数|产品参数|主要参数|参数详情|参数\s*$|"
    r"产品型号|产品图片|常见问题|问答|产品比一比|相关推荐|推荐商品|猜你喜欢|相关产品|同系列产品)"
)


def _zol_cpu_reference_section(result, product):
    """Only the observed primary quote before model lists/questions may bind."""
    parsed = urlsplit(result.get("url", ""))
    if ((product or {}).get("category") != "CPU" or parsed.hostname != "detail.zol.com.cn"
            or not re.fullmatch(r"/cpu/index\d+\.shtml", parsed.path)):
        return None
    title, snippet = result.get("title", ""), result.get("snippet", "")
    if not isinstance(snippet, str):
        return None
    models = _cpu_models(product.get("name", ""))
    headings = list(re.finditer(r"(?m)^#\s+([^\n]+)", snippet))
    if (len(models) != 1 or _cpu_models(title) != models or not headings
            or _cpu_models(headings[0][1]) != models):
        return None
    start = headings[0].end()
    boundary = _ZOL_CPU_BOUNDARY.search(snippet, start)
    end = boundary.start() if boundary else len(snippet)
    # Another H1 begins another product/article, even if no known section label.
    if len(headings) > 1:
        end = min(end, headings[1].start())
    matches = list(_ZOL_CPU_REFERENCE.finditer(snippet, start, end))
    if len(matches) != 1:
        return None
    match = matches[0]
    before = snippet[start:match.start()]
    if any(model != models[0] for model in _cpu_models(before)) or _gpu_models(before):
        return None
    if re.match(r"\s*[-–—~～至到]\s*[￥¥]?\s*\d", snippet[match.end():end]):
        return None
    section = snippet[match.start():match.end()].rstrip()
    quote_end = match.start() + len(section)
    prices = extract_price_candidates({"title": "", "snippet": section, "url": result["url"]})
    if len(prices) != 1 or prices[0]["currency"] != "CNY" or not prices[0]["is_main_price_candidate"]:
        return None
    freshness = re.findall(r"(?:Crawled|Published|Updated|Date)\s*:[^;；\n]{1,120}", snippet, flags=re.I)
    child = dict(result)
    child.update(snippet=section, raw_source_snippet=snippet, derived_from_source_section=True,
                 source_section_kind="zol_cpu_overview_primary_reference_quote_caption",
                 quote_nature="domestic_reference_quote; not current retail price verification",
                 evidence_kind="search_index_reference", is_current_price_verified=False,
                 source_freshness_metadata=freshness,
                 source_section_evidence={"parent_url": result["url"], "parent_title": title,
                                          "raw_snippet_sha256": sha256(snippet.encode("utf-8")).hexdigest(),
                                          "raw_span": [match.start(), quote_end],
                                          "primary_region_span": [start, end],
                                          "offset_basis": "raw_source_snippet_unicode_codepoints",
                                          "section_text": section, "quote_amount": prices[0]["amount"],
                                          "currency": "CNY", "identity": ["CPU", models[0]],
                                          "main_heading": headings[0][1],
                                          "binding": "single_ZOL_CPU_overview_URL_matching_title_H1_and_primary_reference_caption",
                                          "source_freshness_metadata": freshness,
                                          "http_detail_verified": False})
    return child


def _normalize_heading(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).removesuffix("报价")


def _memory_storage_window(title, snippet):
    """Require a matching H1, then stop before product lists/recommendations.

    Search results can prepend an unrelated excerpt before the actual H1.
    Only the explicitly bounded main-product region can supply its quote.
    """
    expected = _normalize_heading(title.split("价格", 1)[0])
    headings = [m for m in re.finditer(r"(?m)^#\s+([^\n]+)", snippet)
                if _normalize_heading(m[1]) == expected]
    if len(headings) != 1:
        return None
    start = headings[0].end()
    end = len(snippet)
    boundary = _RECOMMENDATION.search(snippet, start)
    if boundary:
        end = boundary.start()
    for item in re.finditer(r"(?m)^\s*[*-]\s+([^\n]+)", snippet[start:end]):
        if item[1].strip() not in _NAVIGATION:
            end = start + item.start()
            break
    return start, end


def _identity(text):
    models = _gpu_models(text)
    if models:
        return ("GPU", models[0]) if len(models) == 1 else None
    models = _cpu_models(text)
    return ("CPU", models[0]) if len(models) == 1 else None


def expand_domestic_quote_sections(result, product=None):
    """Keep the original first; append a quote only when title/caption bind it."""
    output = [result]
    if result.get("derived_from_source_section"):
        return output
    zol_cpu = _zol_cpu_reference_section(result, product)
    if zol_cpu:
        output.append(zol_cpu)
        return output
    parsed = urlsplit(result.get("url", ""))
    if parsed.hostname != "product.pconline.com.cn" or not re.search(r"/\d+_price\.html$", parsed.path):
        return output
    title, snippet = result.get("title", ""), result.get("snippet", "")
    if re.search(r"新闻|上市|发布|首发|指导价|定价|促销|优惠", title):
        return output
    if not isinstance(snippet, str):
        return output
    assessment = None
    category = (product or {}).get("category")
    if category in ("RAM", "Storage"):
        path = r"/memory/" if category == "RAM" else r"/(?:dianziyingpan|harddisk)/"
        if not re.search(path, parsed.path):
            return output
        assessment = assess_memory_storage_candidate(product, {**result, "snippet": ""})
        if assessment["verdict"] != "acceptable":
            return output
        window = _memory_storage_window(title, snippet)
        if not window:
            return output
        identity = (category, assessment["source_units"].get("model") or title.split("价格", 1)[0])
    elif category in ("CPUCooler", "PCCase"):
        # Observed H150i LCD / Meshify C pages bind the primary quote before
        # dealer promotions and unrelated products. Other forms stay closed
        # until a real matching-title/H1 example is available.
        path = r"/sanre/" if category == "CPUCooler" else r"/case/"
        if not re.search(path, parsed.path):
            return output
        assessment = assess_other_part_candidate(product, {**result, "snippet": ""})
        if assessment["identity_verdict"] != "acceptable":
            return output
        window = _memory_storage_window(title, snippet)
        if not window:
            return output
        identity = (category, title.split("价格", 1)[0])
    else:
        if not re.search(r"/(?:cpu|vga)/", parsed.path):
            return output
        identity = _identity(title)
        if not identity:
            return output
        window = (0, len(snippet))
    candidates = []
    for pattern in _QUOTES:
        for match in pattern.finditer(snippet):
            if match.start() < window[0] or match.end() > window[1]:
                continue
            before = snippet[:match.start()]
            # A prior different model means this caption may belong to a
            # recommendation/list item instead of the page's primary product.
            if identity[0] in ("CPU", "GPU"):
                prefix_models = _gpu_models(before) if identity[0] == "GPU" else _cpu_models(before)
                other_models = _cpu_models(before) if identity[0] == "GPU" else _gpu_models(before)
                if any(model != identity[1] for model in prefix_models) or other_models or _RECOMMENDATION.search(before):
                    continue
            if re.search(r"(?:指导价|首发价|上市价|原价|划线价)\s*[:：]?\s*$", before[-24:]):
                continue
            prices = extract_price_candidates({"title": "", "snippet": match[0], "url": result["url"]})
            if len(prices) != 1 or prices[0]["currency"] != "CNY" or not prices[0]["is_main_price_candidate"]:
                continue
            candidates.append((match, prices[0]))
    amounts = {price["amount"] for _, price in candidates}
    if len(amounts) != 1:
        return output
    match, price = min(candidates, key=lambda candidate: candidate[0].start())
    section = snippet[match.start():match.end()]
    child = dict(result)
    freshness = re.findall(r"(?:Crawled|Published|Updated|Date)\s*:[^;；\n]{1,120}", snippet, flags=re.I)
    child.update(snippet=section, derived_from_source_section=True,
                 source_section_kind="pconline_primary_domestic_reference_quote_caption",
                 quote_nature="domestic_reference_quote; not current retail price verification",
                 evidence_kind="search_index_reference", is_current_price_verified=False,
                 raw_source_snippet=snippet, source_freshness_metadata=freshness,
                 source_section_evidence={"parent_url": result["url"], "parent_title": title,
                                          "raw_snippet_sha256": sha256(snippet.encode("utf-8")).hexdigest(),
                                          "raw_span": [match.start(), match.end()],
                                          "offset_basis": "raw_source_snippet_unicode_codepoints",
                                          "section_text": section, "quote_amount": price["amount"],
                                          "currency": "CNY", "identity": list(identity),
                                          "binding": "single_product_price_page_title_and_explicit_quote_caption",
                                          "source_freshness_metadata": freshness,
                                          "http_detail_verified": False})
    if assessment:
        child["source_title_identity_assessment"] = assessment
        child["source_section_evidence"]["source_title_identity_assessment"] = assessment
        child["source_section_evidence"]["primary_region_span"] = list(window)
    output.append(child)
    return output
