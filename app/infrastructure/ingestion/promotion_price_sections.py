"""Extract a narrow, consistent SMZDM single-item promotion as fallback evidence.

Identity remains the caller's category-specific responsibility. These snippets
never assert a current price, and do not normalize incomplete publication dates.
"""

from decimal import Decimal
from hashlib import sha256
import re
import unicodedata
from urllib.parse import urlsplit

from app.infrastructure.ingestion.public_price_candidates import extract_price_candidates


_AMOUNT = r"\d+(?:,\d{3})*(?:\.\d{1,2})?"
_PAGE = re.compile(rf"页面价\s*[:：]?\s*[￥¥]\s*({_AMOUNT})")
_PAID = re.compile(rf"实付(?:低至)?\s*({_AMOUNT})\s*元")
_ITEM = re.compile(r"〖([^〗\n]+)〗\s*(\d+)\s*件")
_BOUNDARY = re.compile(r"猜你喜欢|相关文章|其他商城在售|其他在售渠道|电脑数码实时好价排行|商品百科|\d+(?:\.\d+)?%的值友认为|暂无评论")
_CONDITIONS = re.compile(r"需用券|优惠券|券后|满\s*\d|PLUS|概率券|惊喜券|返现|返利|返\s*\d|返.*E卡|晒单|会员|国补|国家补贴|消费券|预售|定金|订金|尾款|二手|翻新|海淘|亚马逊中国|新客|新人|专享|仅限|拼团|以旧换新|白条|信用卡", re.I)


def _compact(value):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", unicodedata.normalize("NFKC", value).upper())


def expand_promotion_price_sections(result):
    """Keep original first; append only a single, internally consistent deal.

    The observed template must state a page price, an explicit selected item and
    one-item quantity, and an agreeing paid price. Conflicting body amounts or
    eligibility conditions are rejected rather than resolved from the headline.
    """
    output = [result]
    if result.get("derived_from_source_section"):
        return output
    parsed = urlsplit(result.get("url", ""))
    if parsed.hostname not in ("www.smzdm.com", "m.smzdm.com") or not re.fullmatch(r"/p/\d+/?", parsed.path):
        return output
    snippet, title = result.get("snippet", ""), result.get("title", "")
    if not isinstance(snippet, str):
        return output
    boundary = _BOUNDARY.search(snippet)
    end = boundary.start() if boundary else len(snippet)
    primary = snippet[:end]
    if _CONDITIONS.search(primary) or _CONDITIONS.search(title):
        return output
    pages, paid, items = list(_PAGE.finditer(primary)), list(_PAID.finditer(primary)), list(_ITEM.finditer(primary))
    if len(pages) != 1 or not paid or len(items) != 1 or items[0][2] != "1":
        return output
    if _compact(items[0][1]) not in _compact(title):
        return output
    amount = Decimal(pages[0][1].replace(",", ""))
    prices = extract_price_candidates({"title": "", "url": result["url"], "snippet": primary})
    if (amount <= 0 or any(Decimal(m[1].replace(",", "")) != amount for m in paid)
            or not prices or any(p["amount"] is None or p["currency"] != "CNY" or Decimal(p["amount"]) != amount for p in prices)):
        return output
    match = pages[0]
    dates = re.findall(r"(?<!\d)(?:(?:\d{4}|\d{2})[-年/]\d{1,2}[-月/]\d{1,2}日?(?:\s+\d{1,2}:\d{2})?|\d{1,2}-\d{1,2}|\d{1,2}:\d{2})\s*发布", primary)
    metadata = re.findall(r"(?:Crawled|Published|Updated|Date)\s*:[^;；\n]{1,120}", snippet, re.I)
    child = dict(result)
    child.update(snippet=snippet[match.start():match.end()], derived_from_source_section=True,
                 source_section_kind="smzdm_consistent_single_item_promotion",
                 reference_price_type="domestic_promotion_reference",
                 quote_nature="domestic_promotion_reference; historical fallback, not current retail verification",
                 eligible_promotion_reference=True, fallback_only=True,
                 evidence_kind="search_index_reference", is_current_price_verified=False,
                 raw_source_snippet=snippet, source_freshness_metadata=metadata,
                 source_section_evidence={
                     "parent_url": result["url"], "parent_title": title,
                     "raw_snippet_sha256": sha256(snippet.encode("utf-8")).hexdigest(),
                     "raw_span": [match.start(), match.end()], "primary_region_span": [0, end],
                     "offset_basis": "raw_source_snippet_unicode_codepoints",
                     "section_text": snippet[match.start():match.end()],
                     "quote_amount": str(amount), "currency": "CNY",
                     "selected_item_text": items[0][1], "source_package_quantity": 1,
                     "publication_date_raw": dates, "source_freshness_metadata": metadata,
                     "conditions": "page price and paid amount agree for one package; no eligibility condition stated in inspected main region",
                     "reference_price_type": "domestic_promotion_reference",
                     "fallback_only": True, "http_detail_verified": False})
    output.append(child)
    return output
