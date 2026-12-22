"""Bind the observed B&H main-product base-price template to its identity.

The result remains search-index evidence, not a fresh HTTP checkout quote.
"""

from hashlib import sha256
from decimal import Decimal
import re
from urllib.parse import urlsplit

from app.infrastructure.ingestion.public_memory_price_candidates import assess_memory_storage_candidate
from app.infrastructure.ingestion.public_other_part_candidates import assess_other_part_candidate
from app.infrastructure.ingestion.public_price_candidates import assess_public_price_candidate, extract_price_candidates


def _title_identity(product, result, title):
    source = {**result, "title": title, "snippet": ""}
    category = product["category"]
    if category in {"CPU", "GPU"}:
        return assess_public_price_candidate(product, source)
    if category in {"RAM", "Storage"}:
        return assess_memory_storage_candidate(product, source)
    return assess_other_part_candidate(product, source)


def expand_retail_quote_sections(result, product=None):
    """Keep the original and append only an unambiguous B&H base-price section."""
    output = [result]
    parsed = urlsplit(result.get("url", ""))
    if (not product or result.get("derived_from_source_section")
            or parsed.hostname not in {"www.bhphotovideo.com", "bhphotovideo.com"}
            or not re.fullmatch(r"/c/product/\d+-REG/[^/]+(?:/overview)?/?", parsed.path)):
        return output
    title, raw = result.get("title", ""), result.get("snippet", "")
    if not isinstance(raw, str) or re.search(r"\b(?:used|refurbished|open.box|coupon|rebate|payboo)\b", title, re.I):
        return output
    assessment = _title_identity(product, result, title)
    if assessment.get("identity_verdict", assessment.get("verdict")) != "acceptable":
        return output
    headings = list(re.finditer(r"(?m)^#\s+([^\n]+)", raw))
    if not headings:
        return output
    heading_assessments = [_title_identity(product, result, heading[1]) for heading in headings]
    if any(row.get("identity_verdict", row.get("verdict")) != "acceptable" for row in heading_assessments):
        return output
    start = headings[0].end()
    boundary = re.search(r"(?im)^\s*(?:Add to Cart|Customers Also|Recommended|Accessories|You May Also)\b", raw[start:])
    if not boundary or not re.match(r"(?i)\s*Add to Cart\b", boundary[0]):
        return output
    end = start + boundary.start()
    region = raw[start:end]
    mfrs = list(re.finditer(r"\bMFR\s*#\s*([A-Z0-9][A-Z0-9._-]*)", region, re.I))
    if len(mfrs) != 1 or mfrs[0][1].upper() not in title.upper():
        return output
    prices = list(re.finditer(r"(?m)^\s*(\$\s*\d+(?:,\d{3})*(?:\.\d{2})?)\s*$", region))
    if len(prices) != 1:
        return output
    stock = re.search(r"(?im)^\s*In Stock\s*\n(?:\s*No Store Display\s*\n)?\s*(\$\s*\d+(?:,\d{3})*(?:\.\d{2})?)\s*(?=\n|$)", region)
    if not stock or stock.span(1) != prices[0].span(1) or mfrs[0].end() >= stock.start():
        return output
    if re.search(r"(?im)^\s*(?:with|after|only for|member(?:ship)?|requires?|using|when you use)\b", region[stock.end(1):]):
        return output
    amount = extract_price_candidates({"title": "", "snippet": stock[1], "url": result["url"]})
    if (len(amount) != 1 or amount[0].get("currency_inferred_from_storefront") != "USD"
            or Decimal(amount[0]["amount"]) <= 0):
        return output
    span = [start + stock.start(1), start + stock.end(1)]
    child = dict(result)
    child.update(snippet=raw[span[0]:span[1]], raw_source_snippet=raw,
                 derived_from_source_section=True,
                 source_section_kind="bh_main_product_base_price",
                 quote_nature="foreign_storefront_reference; not current retail price verification",
                 evidence_kind="search_index_reference", is_current_price_verified=False,
                 source_section_evidence={"parent_url": result["url"], "parent_title": title,
                                          "raw_snippet_sha256": sha256(raw.encode("utf-8")).hexdigest(),
                                          "raw_span": span, "section_text": raw[span[0]:span[1]],
                                          "offset_basis": "raw_source_snippet_unicode_codepoints",
                                          "primary_region_span": [start, end],
                                          "manufacturer_part_number": mfrs[0][1],
                                          "main_product_headings": [heading[1] for heading in headings],
                                          "title_identity_assessment": assessment,
                                          "heading_identity_assessments": heading_assessments,
                                          "currency": "USD", "currency_basis": "whitelisted_US_storefront_hostname_inference",
                                          "binding": "main_product_H1_MFR_title_and_in_stock_base_price",
                                          "http_detail_verified": False})
    output.append(child)
    return output
