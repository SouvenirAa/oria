"""Extract an explicitly advertised minimum from observed single-product pages.

The title supplies its price; other variants, merchant rows and shipping fees
never supply a minimum computed by this module.
"""

from decimal import Decimal
from hashlib import sha256
import re
from urllib.parse import urlsplit

from app.infrastructure.ingestion.public_price_candidates import extract_price_candidates
from app.infrastructure.ingestion.retail_quote_sections import _title_identity


_NUMBER = r"\d[\d.,]*"
_CURRENCY = r"(?:€|EUR|USD|\$|£|GBP)"
_TITLE_MIN = re.compile(r"\b(?:ab|from)\s+(" + _CURRENCY + r"\s*" + _NUMBER + r"|" + _NUMBER + r"\s*" + _CURRENCY + r")(?![A-Z0-9])", re.I)


def expand_comparison_quote_sections(result, product=None):
    """Append a comparison_min child only when a single-product title binds it."""
    output = [result]
    parsed = urlsplit(result.get("url", ""))
    idealo = parsed.hostname in {"idealo.de", "www.idealo.de"} and re.fullmatch(r"/preisvergleich/OffersOfProduct/\d+_-[^/]+\.html", parsed.path)
    geizhals = parsed.hostname in {"geizhals.de", "www.geizhals.de"} and re.fullmatch(r"/[^/]+-a\d+\.html", parsed.path)
    if not product or result.get("derived_from_source_section") or not (idealo or geizhals):
        return output
    title, raw = result.get("title", ""), result.get("snippet", "")
    if not isinstance(raw, str) or re.search(r"\b(?:coupon|rebate|member.only|used|refurbished|open.box)\b", title, re.I):
        return output
    if re.search(r"out of stock|currently unavailable|Es gibt derzeit keine Anbieter für dieses Produkt", raw, re.I):
        return output
    matches = list(_TITLE_MIN.finditer(title))
    if len(matches) != 1:
        return output
    match = matches[0]
    identity_title = title[:match.start()].strip()
    assessment = _title_identity(product, result, identity_title)
    if assessment.get("identity_verdict", assessment.get("verdict")) != "acceptable":
        return output
    headings = re.findall(r"(?m)^#\s+([^\n]+)", raw)
    heading_assessments = [_title_identity(product, result, heading) for heading in headings]
    if any(row.get("identity_verdict", row.get("verdict")) != "acceptable" for row in heading_assessments):
        return output
    prices = extract_price_candidates({"title": "", "snippet": match[1], "url": result["url"]})
    if len(prices) != 1 or prices[0].get("amount_parse_error") or Decimal(prices[0]["amount"]) <= 0:
        return output
    child = dict(result)
    child.update(title=identity_title, snippet=match[1], raw_source_title=title, raw_source_snippet=raw,
                 derived_from_source_section=True, source_section_kind="single_product_comparison_min",
                 reference_price_type="comparison_min",
                 quote_nature="foreign_comparison_advertised_minimum; excludes unknown shipping and is not current retail verification",
                 evidence_kind="search_index_reference", is_current_price_verified=False,
                 source_section_evidence={"parent_url": result["url"], "parent_title": title,
                                          "raw_title_sha256": sha256(title.encode("utf-8")).hexdigest(),
                                          "raw_snippet_sha256": sha256(raw.encode("utf-8")).hexdigest(),
                                          "raw_span": list(match.span(1)), "offset_basis": "raw_source_title_unicode_codepoints",
                                          "section_text": match[1], "native_amount": prices[0]["amount"],
                                          "currency": prices[0].get("currency"), "reference_price_type": "comparison_min",
                                          "title_identity_assessment": assessment, "main_product_headings": headings,
                                          "heading_identity_assessments": heading_assessments,
                                          "freshness_metadata": re.findall(r"(?:Crawled|Published|Updated)\s*:[^;；\n]{1,100}", raw, re.I),
                                          "binding": "strict_single_product_URL_and_title_explicit_ab_from_minimum",
                                          "minimum_computed_from_merchant_or_variant_rows": False,
                                          "http_detail_verified": False})
    output.append(child)
    return output
