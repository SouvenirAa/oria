"""Extract public search evidence without promoting snippets to verified offers.

All amounts retain their original currency. This module performs no network I/O,
currency conversion, database mutation, or final price acceptance.
"""

from decimal import Decimal, InvalidOperation
import re
import unicodedata
from urllib.parse import urlsplit

from app.infrastructure.ingestion.zol_matching import BRANDS, cpu_model


def _norm(value):
    text = str(value or "").replace("™", "").replace("®", "").replace("©", "")
    return unicodedata.normalize("NFKC", text).upper()


def parse_search_results(content):
    """Return a flat list of results, preserving one-based query_index and rank."""
    if not isinstance(content, str):
        raise TypeError("search markdown content must be a string")
    results = []
    queries = list(re.finditer(r"^## Query (\d+):\s*(.*)$", content, re.M))
    for query_pos, query in enumerate(queries):
        block = content[query.end():queries[query_pos + 1].start() if query_pos + 1 < len(queries) else len(content)]
        combined_pool = bool(re.search(r"^Query batch combined: true\s*$", block, re.M))
        headings = list(re.finditer(r"^### (\d+)\.\s*(.*)$", block, re.M))
        for pos, heading in enumerate(headings):
            body = block[heading.end():headings[pos + 1].start() if pos + 1 < len(headings) else len(block)]
            url_match = re.search(r"^-\s*\*\*URL\*\*:\s*(\S+)", body, re.M)
            if not url_match:
                continue
            snippet = body[:url_match.start()] + body[url_match.end():]
            lines = [re.sub(r"^-\s+", "", line.strip()) for line in snippet.splitlines() if line.strip() and line.strip() != "---"]
            results.append({"query_index": int(query[1]), "query": query[2].strip(), "rank": int(heading[1]),
                            "title": heading[2].strip(), "url": url_match[1].strip(), "snippet": "\n".join(lines),
                            "evidence_kind": "search_index_reference", "query_batch_combined": combined_pool,
                            "query_result_attribution": "common_source_pool_not_per_query_attribution" if combined_pool else "provider_query_section"})
    return results


_NUMBER = r"[\d?？]+(?:[.,][\d?？]+|[ \u00a0\u202f]\d{3}(?!\d))*(?:\^\{\.\d+\})?"
_CURRENCY = r"(?:(?<![A-Za-z])(?:US\s*\$|HK\s*\$|NT\s*\$|AU\s*\$|CA\s*\$|SG\s*\$|NZ\s*\$|CNY|RMB|USD|HKD|TWD|AUD|CAD|SGD|NZD|GBP|EUR|IQD|JPY|RUB|KRW)(?![A-Za-z])|人民币|美元|美金|英镑|英鎊|欧元|歐元|港元|港币|港幣|日元|日圓|円|加元|澳元|韩元|韓元|新台币|新台幣|台币|台幣|臺幣|[￥¥$£€₹฿])"
# A next-line currency symbol starts its own price, never the prior model's suffix.
_AMOUNTS = re.compile(rf"(?P<prefix>{_CURRENCY})\s*(?P<before>{_NUMBER})(?!\d|[.,]\d)(?P<prefix_multiplier>万|千)?|(?<![\d.,\u00a0\u202f])(?P<after>{_NUMBER})(?!\s*[\r\n]\s*[￥¥$£€₹฿])\s*(?P<suffix_multiplier>万|千)?(?!{_CURRENCY}\s*[\d?？])(?P<suffix>{_CURRENCY}|元)(?![A-Za-z\d])", re.I)
_CNY_DOMAINS = ("jd.com", "taobao.com", "tmall.com", "1688.com", "pinduoduo.com", "suning.com", "gome.com.cn", "zol.com.cn", "pconline.com.cn", "smzdm.com", "manmanbuy.com")
_USD_STOREFRONTS = ("amazon.com", "walmart.com", "bestbuy.com", "newegg.com", "bhphotovideo.com", "microcenter.com", "centralcomputer.com")
# Source/region evidence is saved in coverage-expansion-20261017/source-diagnosis.
_REGIONAL_DOLLAR_STOREFRONTS = {"pricespy.co.nz": "NZD", "pccasegear.com": "AUD"}


def _currency(token, url):
    token = re.sub(r"\s+", "", token).upper()
    host = (urlsplit(url).hostname or "").lower()
    if token in {"￥", "¥"} and host.endswith(".jp"):
        return None
    explicit = {"CNY": "CNY", "RMB": "CNY", "人民币": "CNY", "￥": "CNY", "元": "CNY",
                "US$": "USD", "USD": "USD", "£": "GBP", "GBP": "GBP", "€": "EUR", "EUR": "EUR",
                "HK$": "HKD", "HKD": "HKD", "港元": "HKD", "NT$": "TWD", "TWD": "TWD", "新台币": "TWD", "新台幣": "TWD",
                "AU$": "AUD", "AUD": "AUD", "CA$": "CAD", "CAD": "CAD", "SG$": "SGD", "SGD": "SGD", "NZ$": "NZD", "NZD": "NZD",
                "IQD": "IQD", "JPY": "JPY", "日元": "JPY", "円": "JPY", "₹": "INR", "฿": "THB"}
    explicit.update({"美元": "USD", "美金": "USD", "英镑": "GBP", "英鎊": "GBP", "欧元": "EUR", "歐元": "EUR",
                     "港币": "HKD", "港幣": "HKD", "日圓": "JPY", "加元": "CAD", "澳元": "AUD", "韩元": "KRW", "韓元": "KRW",
                     "RUB": "RUB", "KRW": "KRW", "台币": "TWD", "台幣": "TWD", "臺幣": "TWD"})
    if token == "¥":
        return "CNY" if any(host == domain or host.endswith("." + domain) for domain in _CNY_DOMAINS) else None
    return explicit.get(token)


def _amount_role(text, start, end):
    before, after = text[max(0, start - 45):start], text[end:end + 55]
    markers = list(re.finditer(r"原价|划线价|指导价|首发价|建议零售价|MSRP|RRP|ORIGINAL(?: PRICE)?|\bWAS\b|现价|当前价|到手价|售价|参考报价|CURRENT PRICE|SALE PRICE", before, re.I))
    if markers and re.search(r"原价|划线价|指导价|首发价|建议零售价|MSRP|RRP|ORIGINAL|WAS", markers[-1][0], re.I):
        return "original_or_list_price"
    if re.search(r"(?:满|每满|减|省)\s*$|(?:优惠券|券额|立减|直降|减免|折扣|便宜|节省|省下|立省)\s*[:：]?\s*$|(?:COUPON|SAVE|DISCOUNT)\s*$", before, re.I) or re.match(r"\s*(?:OFF\b|COUPON\b|DISCOUNT\b)", after, re.I):
        return "promotion_condition"
    if re.search(r"(?:SHIPPING|DELIVERY|运费|邮费)\s*[:：]?\s*$", before, re.I) or re.match(r"\s*(?:SHIPPING|DELIVERY|运费|邮费)", after, re.I):
        return "shipping"
    if re.match(r"\s*(?:[/／]\s*(?:月|MONTH|MO\b|WEEK|WK\b)|每月|PER MONTH)", after, re.I) or re.search(r"(?:MONTHLY PAYMENTS?|PAYMENTS? OF)\s*$", before, re.I):
        return "installment"
    if re.match(r"\s*[,，]?\s*(?:AT THE TIME OF PURCHASE|YESTERDAY|购买时|昨天|去年)", after, re.I):
        return "historical_observation"
    return "advertised_reference"


def _monetary_number(number):
    """Parse a complete token; retain uncertain locale formats without a value."""
    if "?" in number or "？" in number:
        return None, "incomplete_monetary_token", None
    # Search renderers can expose raised cents as $499^{.99}; keep number raw.
    value = re.sub(r"\^\{(\.\d+)\}$", r"\1", number).replace("\u00a0", " ").replace("\u202f", " ")
    if " " in value:
        if not re.fullmatch(r"\d{1,3}(?: \d{3})+(?:[.,]\d{1,2})?", value):
            return None, "ambiguous_grouping", None
        value = value.replace(" ", "")
    if "," in value and "." in value:
        decimal, grouping = (",", ".") if value.rfind(",") > value.rfind(".") else (".", ",")
        whole, fraction = value.rsplit(decimal, 1)
        if (value.count(decimal) != 1 or len(fraction) not in (1, 2)
                or not re.fullmatch(r"\d{1,3}(?:" + re.escape(grouping) + r"\d{3})+", whole)):
            return None, "ambiguous_mixed_separators", None
        return Decimal(whole.replace(grouping, "") + "." + fraction), None, "decimal_comma" if decimal == "," else "decimal_point"
    if "," in value:
        if value.count(",") == 1 and len(value.rsplit(",", 1)[1]) in (1, 2):
            return Decimal(value.replace(",", ".")), None, "decimal_comma"
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+", value):
            return Decimal(value.replace(",", "")), None, "comma_thousands"
        return None, "ambiguous_comma_format", None
    if "." in value:
        if value.count(".") == 1 and len(value.rsplit(".", 1)[1]) in (1, 2):
            return Decimal(value), None, "decimal_point"
        if value.count(".") > 1 and re.fullmatch(r"\d{1,3}(?:\.\d{3})+", value):
            return Decimal(value.replace(".", "")), None, "dot_thousands"
        return None, "ambiguous_dot_format", None
    return Decimal(value), None, "integer"


def extract_price_candidates(result):
    """Only explicit monetary expressions; specification/rating digits are ignored."""
    text = result.get("title", "") + "\n" + result.get("snippet", "")
    prices = []
    for match in _AMOUNTS.finditer(text):
        number = match["before"] or match["after"]
        token = match["prefix"] or match["suffix"]
        try:
            amount, amount_error, amount_format = _monetary_number(number)
        except InvalidOperation:
            continue
        if amount is not None and amount <= 0:
            continue
        multiplier = match["prefix_multiplier"] or match["suffix_multiplier"]
        if amount is not None:
            amount *= {"万": 10000, "千": 1000}.get(multiplier, 1)
        role = "ambiguous_number_format" if amount_error else _amount_role(text, match.start(), match.end())
        currency = _currency(token, result.get("url", ""))
        if token in {"￥", "¥"} and re.search(r"税込|税抜|\bJPY\b|日元|日圓|円", text, re.I):
            currency = "JPY"
        if currency is None:
            neighboring_code = re.match(r"\s*(USD|AUD|CAD|HKD|SGD|NZD|TWD|JPY)\b", text[match.end():], re.I)
            preceding_code = re.search(r"\b(USD|AUD|CAD|HKD|SGD|NZD|TWD|JPY)\s*$", text[max(0, match.start() - 12):match.start()], re.I)
            explicit_code = neighboring_code or preceding_code
            if explicit_code:
                currency = explicit_code[1].upper()
        if token == "元" and not re.search(r"人民币|RMB|CNY|￥", text, re.I):
            if re.search(r"NT\s*\$|TWD|新台币|新台幣|台币|台幣|臺幣", text, re.I):
                currency = "TWD"
            elif (urlsplit(result.get("url", "")).hostname or "").endswith((".tw", ".hk", ".jp")):
                currency = None
        host = (urlsplit(result.get("url", "")).hostname or "").lower()
        inferred_currency = None
        inference_basis = None
        if currency is None and token == "$":
            if any(host == domain or host.endswith("." + domain) for domain in _USD_STOREFRONTS):
                inferred_currency = "USD"
            elif ((host == "corsair.com" or host.endswith(".corsair.com"))
                  and urlsplit(result.get("url", "")).path.startswith("/us/en/p/")):
                inferred_currency = "USD"
                inference_basis = "observed_official_US_product_storefront_path"
            else:
                inferred_currency = next((code for domain, code in _REGIONAL_DOLLAR_STOREFRONTS.items()
                                          if host == domain or host.endswith("." + domain)), None)
        elif currency is None and token in {"￥", "¥"} and host.endswith(".jp"):
            inferred_currency = "JPY"
        if currency == "EUR" and amount_format == "comma_thousands" and number.count(",") == 1:
            amount, amount_error, amount_format, role = None, "ambiguous_single_comma_eur", None, "ambiguous_number_format"
        prices.append({"amount": format(amount, "f") if amount is not None else None, "currency": currency,
                       "number_token": number, "amount_format": amount_format, "amount_parse_error": amount_error,
                       "currency_inferred_from_storefront": inferred_currency,
                       "currency_inference_basis": (inference_basis or ("observed_whitelisted_US_storefront_hostname" if inferred_currency == "USD" else "observed_Japanese_storefront_hostname" if inferred_currency == "JPY" else "reviewed_regional_storefront_hostname")) + "; not verified page currency" if inferred_currency else None,
                       "currency_token": token, "raw": match[0], "role": role,
                       "is_main_price_candidate": role == "advertised_reference", "evidence_kind": "search_index_reference",
                       "span": [match.start(), match.end()], "context": text[max(0, match.start() - 55):match.end() + 55]})
    return prices


def _gpu_models(value):
    text = _norm(value).replace("GEFORCE", " GEFORCE ").replace("RADEON", " RADEON ")
    text = _AMOUNTS.sub(" ", text)
    text = re.sub(r"\bRX\s*580\s*(2048|2304)\s*SP\b", r"RX580 \1SP", text)
    shorthand = re.compile(r"((RTX|GTX|RX)\s*\d{3,4}(?:\s*(?:TI|SUPER|XTX|XT|GRE))?)\s*[/／]\s*(\d{3,4}(?:\s*(?:TI|SUPER|XTX|XT|GRE))?)")
    while shorthand.search(text):
        text = shorthand.sub(lambda m: m[1] + " " + m[2] + " " + m[3], text)
    models = []
    for match in re.finditer(r"(?<![A-Z0-9])(RTX|GTX|GTS|GT|RX)\s*[- ]?\s*([A]?\d{3,4})", text):
        tail, parts = text[match.end():], [match[1], match[2]]
        for pattern in (r"^\s*(TI|XTX|XT|GRE|GME)(?![A-Z])", r"^\s*(SUPER)(?![A-Z])", r"^\s*(D)(?=\s|V[2-9]|\d{2}G|[^A-Z0-9]|$)"):
            extra = re.search(pattern, tail)
            if extra:
                parts.append(extra[1]); tail = tail[extra.end():]
        if parts[-1] == "D":
            version = re.search(r"^\s*(V[2-9])\b", tail)
            if version:
                parts.append(version[1])
        if match[1] == "RTX" and re.fullmatch(r"20[678]0", match[2]) and re.match(r"^S(?=[-\s]|$)", tail):
            parts.append("SUPER")
        if parts[:2] == ["RX", "580"]:
            model_region = re.split(r"(?<![A-Z0-9])(?:RTX|GTX|RX)\s*\d", tail, maxsplit=1)[0]
            shader_variant = re.search(r"(?<!\d)(2048|2304)\s*SP\b", model_region)
            if shader_variant:
                parts.append(shader_variant[1] + "SP")
        if re.search(r"\bQUADRO\s*$", text[:match.start()]):
            parts.insert(0, "QUADRO")
        models.append(" ".join(parts))
    models += ["RX " + m[1] + " " + m[2] for m in re.finditer(r"(?<![A-Z0-9])([5679]\d{3})\s*(XTX|XT|GRE)(?![A-Z])", text)]
    families = {m.split()[0] for m in models}
    if len(families) == 1:
        family = next(iter(families))
        for m in re.finditer(r"[、/／或和]\s*(\d{3,4})\s*(TI|SUPER|XT|XTX|GRE)?(?![A-Z0-9])", text):
            models.append(family + " " + m[1] + (" " + m[2] if m[2] else ""))
    arc_matches = list(re.finditer(r"\bARC\s*(PRO\s*)?([AB]\d{2,3})\b", text))
    models += ["ARC " + ("PRO " if m[1] else "") + m[2] for m in arc_matches]
    if not arc_matches:
        models += ["ARC " + m[1] for m in re.finditer(r"\b([AB][357]\d{2})\b", text)]
    for pattern in (
        r"(?<![A-Z0-9])(HD)\s*[- ]?(\d{4})(?![A-Z0-9])",
        r"(?<![A-Z0-9])(R[579])\s*[- ]?([23]\d{2}(?:X2|X)?)(?![A-Z0-9])",
        r"\b(RX\s+VEGA)\s*(56|64)(?![A-Z0-9])",
        r"\b(QUADRO)\s+(P\d{3,4}|G[PV]100)(?![A-Z0-9])",
        r"\b(RADEON\s+(?:AI\s+)?PRO)\s+([RW]X?\s*\d{4}S?)(?![A-Z0-9])",
    ):
        for match in re.finditer(pattern, text):
            family = re.sub(r"\s+", " ", match[1])
            models.append(family + " " + re.sub(r"\s+", "", match[2]))
            slash = re.match(r"((?:\s*[/／]\s*[A-Z]{0,2}\d{3,4}(?:X2|X|S)?(?![A-Z0-9]))+)", text[match.end():])
            if slash:
                models += [family + " " + code for code in re.findall(r"[A-Z]{0,2}\d{3,4}(?:X2|X|S)?", slash[1])]
    for match in re.finditer(r"\bRTX\s+PRO\s+(\d{4})(?![A-Z0-9])", text):
        tail = re.split(r"\bRTX\s+PRO\s+\d{4}", text[match.end():], maxsplit=1)[0]
        editions = []
        if match[1] == "6000" and re.search(r"\bWORKSTATION\b|工作站版", tail):
            editions.append("WORKSTATION")
        if match[1] == "6000" and re.search(r"\bSERVER\b|服务器版|伺服器版", tail):
            editions.append("SERVER")
        models += ["RTX PRO " + match[1] + (" " + edition if edition else "") for edition in editions or [""]]
    return sorted(set(models))


def _cpu_models(value):
    text = _norm(value).replace("酷睿", "CORE ").replace("锐龙", "RYZEN ").replace("速龙", "ATHLON ")
    text = _AMOUNTS.sub(" ", text)
    text = re.sub(r"(\d{4})\s*W\s*X\b", r"\1WX", text)
    text = re.sub(r"(?<![A-Z0-9])\d+(?:\.\d+)?\s*(?:GHZ|MHZ|GB|MB|TB|W|瓦)(?![A-Z0-9])", " ", text)
    models = []
    models += [m[1] for m in re.finditer(r"(?<![A-Z0-9])(G\d{4}T?)(?![A-Z0-9])", text)]
    for match in re.finditer(r"\bEPYC\s*(\d(?:\d{3}|[A-Z]\d{2})(?:PX|P|F|S)?)(?![A-Z0-9])", text):
        models.append("EPYC " + match[1])
        slash = re.match(r"((?:\s*[/／]\s*\d(?:\d{3}|[A-Z]\d{2})(?:PX|P|F|S)?(?![A-Z0-9]))+)", text[match.end():])
        if slash:
            models += ["EPYC " + code for code in re.findall(r"\d(?:\d{3}|[A-Z]\d{2})(?:PX|P|F|S)?", slash[1])]
    for match in re.finditer(r"\b(ATHLON|SEMPRON)\s*(?:X[24]\s+)?(\d{3,4}(?:GE|G|K)?)(?![A-Z0-9])", text):
        codes = [match[2]]
        slash = re.match(r"((?:\s*[/／]\s*\d{3,4}(?:GE|G|K)?(?![A-Z0-9]))+)", text[match.end():])
        if slash:
            codes += re.findall(r"\d{3,4}(?:GE|G|K)?", slash[1])
        for code in codes:
            models.append(code if code.endswith(("GE", "G")) else match[1] + " " + code)
    for match in re.finditer(r"\bXEON\s*(?:(GOLD|SILVER|BRONZE|PLATINUM)\s*)?(?:(E[357]?|W)\s*[- ]\s*)?(\d{4,5}[A-Z]?)(?:\s*(V[1-6]))?", text):
        models.append("XEON " + ((match[1] + " ") if match[1] else "") + ((match[2] + "-") if match[2] else "") + match[3] + ((" " + match[4]) if match[4] else ""))
    for match in re.finditer(r"(?:ULTRA\s*[3579]\s*[- ]?\d{3}[A-Z]{0,3}(?:\s+PLUS)?|I[3579]\s*[- ]?\d{3,5}[A-Z]{0,3}|(?:RYZEN|THREADRIPPER|ATHLON|FX|A[468]|A1[02])\s*(?:[3579]\s+)?(?:PRO\s+)?[- ]?\d{4,5}(?:X3D2?|WX|XT|GE|GT|AF|HX|HS|[XGKTFESUH])?)", text):
        model = cpu_model(match[0])
        if model:
            models.append(model)
        slash_tail = text[match.end():]
        slash = re.match(r"((?:\s*[/／]\s*\d{4,5}[A-Z]{0,3})+)", slash_tail)
        if slash:
            prefix = re.match(r"I[3579]-", model or "")
            for code in re.findall(r"\d{4,5}[A-Z]{0,3}", slash[1]):
                models.append((prefix[0] if prefix else "") + code)
    if not models:
        fallback = cpu_model(text)
        if fallback and (re.search(r"RYZEN|THREADRIPPER|XEON|ATHLON|\bCORE\b", text) or re.search(r"[A-Z]", fallback)):
            models.append(fallback)
    core_prefixes = {m.split("-")[0] + "-" for m in models if re.match(r"I[3579]-", m)}
    if len(core_prefixes) == 1:
        prefix = next(iter(core_prefixes))
        for match in re.finditer(r"(?<![A-Z0-9])(\d{4,5}(?:KF|KS|K|F|T)?)(?=散片|处理器|CPU|\b)", text):
            code = match[1]
            if code.isdigit() and not re.match(r"散片|处理器|CPU", text[match.end():]):
                continue
            models.append(prefix + code)
    if re.search(r"AMD|RYZEN|THREADRIPPER", text):
        for code in re.findall(r"(?<![A-Z0-9])(\d{4}(?:X3D2?|WX|XT|GE|GT|X|G))(?![A-Z0-9])", text):
            if "PRO " + code not in models:
                models.append(code)
    models = [m.removeprefix("PRO ") if m.endswith("WX") else m for m in models]
    models = [m for m in models if not (re.fullmatch(r"\d000", m) and re.search(re.escape(m) + r"\s*(?:SERIES|系列)", text))]
    return sorted(set(models))


def _brand(value, title=False, prefer_component_vendor=False):
    text, found = _norm(value), []
    for canonical, aliases in BRANDS.items():
        traditional = {"ASROCK": ("華擎",), "ASUS": ("華碩",), "SAPPHIRE": ("藍寶石",), "COLORFUL": ("七彩虹",), "GALAX": ("影馳",), "GAINWARD": ("耕昇",), "INNO3D": ("映眾",), "ZOTAC": ("索泰",), "POWERCOLOR": ("撼訊",)}
        for alias in (canonical, *aliases, *traditional.get(canonical, ())):
            alias = _norm(alias)
            if not title and text == alias:
                return canonical
            pattern = re.escape(alias) if not alias.isascii() else r"(?<![A-Z0-9])" + re.escape(alias) + r"(?![A-Z0-9])"
            match = re.search(pattern, text)
            if title and match:
                found.append((match.start(), -len(alias), canonical))
    if prefer_component_vendor:
        board = [hit for hit in found if hit[2] not in {"AMD", "INTEL", "NVIDIA"}]
        if board:
            found = board
    return min(found)[2] if found else (None if title else text)


def _local_brand(product):
    brand = _brand(product.get("brand"))
    if product.get("category") == "CPU" and not brand:
        named_brand = _brand(product.get("name"), title=True)
        if named_brand in {"AMD", "INTEL"}:
            return named_brand
    return brand


def _vram(value):
    return sorted({int(m[1]) / (1024 if m[2] == "MB" else 1)
                   for m in re.finditer(r"(?<!\d)(\d+)\s*(GB(?![A-Z])|MB(?![A-Z])|G(?=$|[^A-Z]|D[3-7]|6X))", _norm(value))
                   if 0 < int(m[1]) / (1024 if m[2] == "MB" else 1) <= 128})


def _memory_generation(value):
    match = re.search(r"\b(GDDR[3-7]X?|DDR[3-5])\b", _norm(value))
    return match[1] if match else None


def _retail_creation_date_context(result, prices):
    """Known retail/comparison product pages have creation and indexing dates."""
    parsed = urlsplit(result.get("url", ""))
    host = (parsed.hostname or "").lower().removeprefix("www.")
    known = ((host == "idealo.de" and re.match(r"/preisvergleich/OffersOfProduct/\d+[_/]", parsed.path))
             or (host == "newegg.com" and re.search(r"/p/[A-Z0-9-]+/?$", parsed.path, re.I))
             or (host == "pangoly.com" and re.match(r"/en/product/[^/]+/?$", parsed.path))
             or (host == "bhphotovideo.com" and re.match(r"/c/product/\d+-REG/", parsed.path)))
    main = [p for p in prices if p["is_main_price_candidate"]]
    if not known or not main or any(p.get("amount_parse_error") for p in prices):
        return False
    if host != "idealo.de":
        return True
    title_prices = [p for p in extract_price_candidates({**result, "snippet": ""}) if p["is_main_price_candidate"]]
    return bool(re.search(r"\bab\s+(?:[€£$]\s*)?\d", result.get("title", ""), re.I)
                and title_prices)


def assess_public_price_candidate(product, result):
    """Assess identity separately from monetary evidence; never accept an offer."""
    category = product.get("category")
    title, snippet = result.get("title", ""), result.get("snippet", "")
    raw = product.get("raw_record") or {}
    text = title + "\n" + snippet
    prices = extract_price_candidates(result)
    reasons, conflicts, uncertain = [], [], []
    details = {"local_brand": _local_brand(product),
               "source_brand": _brand(title, title=True, prefer_component_vendor=category == "GPU") or _brand(snippet, title=True, prefer_component_vendor=category == "GPU")}
    if details["local_brand"] != _brand(product.get("brand")):
        details["local_brand_basis"] = "observed_cpu_manufacturer_in_local_name"
    local_brand_text = _norm(product.get("brand"))
    if local_brand_text and details["source_brand"] in {None, "AMD", "INTEL", "NVIDIA"} and re.search(r"(?<![A-Z0-9])" + re.escape(local_brand_text) + r"(?![A-Z0-9])", _norm(title)):
        details["source_brand"] = details["local_brand"]
    if category == "GPU" and details["source_brand"] in {None, "AMD", "INTEL", "NVIDIA"}:
        snippet_brand = _brand(snippet, title=True, prefer_component_vendor=True)
        if snippet_brand and snippet_brand not in {"AMD", "INTEL", "NVIDIA"}:
            details["source_brand"] = snippet_brand
        else:
            host = urlsplit(result.get("url", "")).hostname or ""
            official = {"powercolor.com": "POWERCOLOR", "asrock.com": "ASROCK", "asus.com": "ASUS", "msi.com": "MSI", "gigabyte.com": "GIGABYTE", "pny.com": "PNY", "palit.com": "PALIT", "zotac.com": "ZOTAC"}
            for domain, canonical in official.items():
                if host == domain or host.endswith("." + domain):
                    details["source_brand"] = canonical
                    details["source_brand_basis"] = "observed_manufacturer_hostname"
                    break
    price_ambiguities = []
    if any(price.get("amount_parse_error") == "incomplete_monetary_token" for price in prices):
        price_ambiguities.append("金额含缺位或掩码，保留完整原文但不采用数值")
    if any(price.get("amount_parse_error") not in {None, "incomplete_monetary_token"} for price in prices):
        price_ambiguities.append("金额分隔符或小数格式存在歧义，保留完整原文但不采用数值")
    parsed_url = urlsplit(result.get("url", ""))
    collection_page = bool(re.search(r"/mall/active/|/clp/|/search(?:[/?]|$)|/jiage/|/shop/|/b/|/p/pl(?:[/?]|$)", parsed_url.path, re.I)
                           or re.search(r"AMD精选显卡|价格报价行情|商品列表|全部商品|\bFOR SALE\b|\bMODELS(?: GPUS)?\s*$", title, re.I))
    if collection_page:
        price_ambiguities.append("来源为集合/搜索/活动页，摘要价格可能属于其他商品，需确认商品详情")
    if category not in {"CPU", "GPU"}:
        uncertain.append("此模块尚未实现该类别身份与包装规格判定，保留候选供详情核实")
    else:
        parser = _cpu_models if category == "CPU" else _gpu_models
        local_models = parser(product.get("name", "")) or parser(raw.get("chipset", ""))
        title_models, snippet_models = parser(title), parser(snippet)
        source_models = title_models or snippet_models
        details.update(local_models=local_models, title_models=title_models, snippet_models=snippet_models)
        if len(set(title_models + snippet_models)) > 1:
            price_ambiguities.append("搜索标题/摘要混列不同型号，金额不能自动归属于本商品")
        if len(local_models) != 1:
            uncertain.append("本地完整型号无法唯一识别")
        if len(source_models) > 1:
            uncertain.append("来源标题/摘要包含多个不同硬件型号，必须确认具体 SKU 与对应价格")
        elif not source_models:
            uncertain.append("来源标题与摘要未明确完整硬件型号")
        elif len(local_models) == 1 and local_models[0] != source_models[0]:
            conflicts.append(f"核心型号/关键版本冲突：{local_models[0]} / {source_models[0]}")
        else:
            reasons.append("完整核心型号相符；常规 OC/颜色/包装差异不单独否决参考候选")
        if details["source_brand"] and details["source_brand"] != details["local_brand"]:
            if category == "GPU" and details["source_brand"] in {"AMD", "INTEL", "NVIDIA"}:
                uncertain.append("来源只明确芯片厂商，成品板卡品牌尚不明确")
            else:
                conflicts.append(f"成品品牌冲突：{details['local_brand']} / {details['source_brand']}")
        elif not details["source_brand"]:
            uncertain.append("来源未明确成品品牌")
        if category == "GPU":
            memory = raw.get("memory")
            local_caps = [float(memory)] if isinstance(memory, (int, float)) and memory > 0 else _vram(product.get("name", ""))
            source_caps = _vram(title)
            if not source_caps and len(set(title_models + snippet_models)) <= 1:
                source_caps = _vram(snippet)
            details.update(local_vram_gb=local_caps, source_vram_gb=source_caps)
            if local_caps and source_caps and set(local_caps).isdisjoint(source_caps):
                conflicts.append(f"显存容量冲突：{local_caps}GB / {source_caps}GB")
            elif len(source_caps) > 1:
                uncertain.append("来源列出多种显存容量，需确认价格对应 SKU")
            elif not source_caps:
                uncertain.append("来源摘要缺显存容量，需详情确认版本")
            local_type = _memory_generation(raw.get("memory_type")) or _memory_generation(product.get("name"))
            source_type = _memory_generation(title) or (_memory_generation(snippet) if len(set(title_models + snippet_models)) <= 1 else None)
            if local_type == "DDR5" and _memory_generation(product.get("name")) == "GDDR5":
                local_type = "GDDR5"
            details.update(local_memory_type=local_type, source_memory_type=source_type)
            if local_type and source_type and local_type != source_type:
                conflicts.append(f"显存代际/类型冲突：{local_type} / {source_type}")
    if re.search(r"板\s*U|主板套装|CPU套装|整机|[+＋]\s*(?:主板|B[345678]\d{2}|Z[23456789]\d{2}|MOTHERBOARD)|MOTHERBOARD\s+BUNDLE|(?:\b[2-9]\s*[- ]?PACK\b)", text, re.I):
        uncertain.append("来源存在组合/多件装标记，不能默认单件或均摊报价")
    retail_creation_date = _retail_creation_date_context(result, prices)
    freshness = re.findall(r"(?:Published|Crawled|Updated|Date)\s*:[^;；\n]{1,120}", text, re.I)
    historical_text = re.sub(r"\b(?:CRAWLED|UPDATED)\s*:?\s*\d+(?:\.\d+)?\+?\s*(?:YEARS?|MONTHS?|WEEKS?|DAYS?|HOURS?)\s+AGO", "", text, flags=re.I)
    if retail_creation_date:
        historical_text = re.sub(r"\b(?:PUBLISHED|CRAWLED|UPDATED)\s*:\s*\d+(?:\.\d+)?\+?\s*(?:YEARS?|MONTHS?|WEEKS?|DAYS?|HOURS?)\s+AGO", "", historical_text, flags=re.I)
    historical_text = re.sub(r"UPDATED\s+\d+\+?\s*(?:YEARS?|MONTHS?|DAYS?)\s+AGO", "", historical_text, flags=re.I)
    explicit_history = bool(re.search(r"历史低价|历史价|过期|已结束|PRICE HISTORY", historical_text, re.I))
    historical = explicit_history or (not retail_creation_date and bool(re.search(r"\d+\s+(?:YEARS?|MONTHS?|DAYS?)\s+AGO|\d+\s*[年月天]前", historical_text, re.I)))
    publication_date = re.search(r"(?<![A-Z])DATE:\s*(20\d{2})(?:[-年]\d{1,2})?", text, re.I)
    captured_year = re.match(r"20\d{2}", str(result.get("captured_at", "")))
    if publication_date and captured_year and not retail_creation_date and int(publication_date[1]) < int(captured_year[0]):
        historical = True
    launch_pricing = bool(re.search(r"上市|发布|發布|开卖|開賣|开售|正式发售|首发|首發|预售|預售|定价|定價|\bLAUNCH(?:ES|ED|ING)?\b|LAUNCH PRICE", text, re.I))
    promo = bool(re.search(r"SMZDM\.COM|MANMANBUY\.COM|REDDIT\.COM/R/BUILDAPCSALES", result.get("url", ""), re.I))
    used = bool(re.search(r"\bUSED\b|SECOND.?HAND|REFURBISHED|二手|翻新|闲鱼|闲置", text, re.I))
    unavailable = bool(re.search(r"OUT OF STOCK|SOLD OUT|缺货|无货|下架", text, re.I))
    if re.search(r"领券|券后|滿減|满减|满\s*\d+|国补|补贴后|定金|订金|限整機|限整机|搭机|搭售|限整套|WITH BUILD|COUPON", text, re.I):
        price_ambiguities.append("存在优惠条件、预付款或搭售条件，需确认适用价格")
    verdict = "incorrect" if conflicts else "needs_review" if uncertain else "acceptable"
    main_prices = [p for p in prices if p["is_main_price_candidate"]]
    distinct = {(p["amount"], p["currency"]) for p in main_prices}
    if not main_prices:
        price_state = "no_numeric_price"
    elif used:
        price_state = "used_or_refurbished_reference"
    elif historical or promo:
        price_state = "historical_or_promotion_reference"
    elif launch_pricing:
        price_state = "launch_pricing_reference"
    elif unavailable:
        price_state = "unavailable_reference"
    elif len(distinct) > 1:
        price_state = "multiple_prices_need_detail"
    elif all(p["currency"] is None and p.get("currency_inferred_from_storefront") for p in main_prices):
        price_state = "inferred_foreign_currency_reference"
    elif any(p["currency"] is None for p in main_prices):
        price_state = "unknown_currency_reference"
    elif all(p["currency"] != "CNY" for p in main_prices):
        price_state = "foreign_currency_reference"
    else:
        price_state = "cny_search_reference_candidate"
    eligible = verdict == "acceptable" and price_state == "cny_search_reference_candidate" and not price_ambiguities
    return {"product_id": product.get("product_id"), "category": category, "local_name": product.get("name"),
            "identity_verdict": verdict, "verdict": verdict, "reasons": conflicts + uncertain + reasons,
            "comparisons": details, "prices": prices, "price_state": price_state,
            "evidence_kind": "search_index_reference", "is_current_price_verified": False,
            "is_final_price_accepted": False, "historical_marker": historical, "promotion_source": promo,
            "eligible_index_reference": eligible, "price_ambiguities": price_ambiguities,
            "requires_detail_verification": not eligible,
            "requires_detail_for_current_retail_price": True,
            "collection_page": collection_page, "launch_pricing": launch_pricing,
            "publication_date_text": publication_date[0] if publication_date else None,
            "retail_product_publication_is_creation_metadata": retail_creation_date,
            "source_freshness_metadata": freshness or result.get("source_freshness_metadata", []),
            "used_or_refurbished": used, "unavailable": unavailable,
            "evidence": {**{key: result.get(key) for key in ("query_index", "query", "rank", "title", "url", "snippet", "captured_at", "result_file", "result_file_sha256", "query_batch_combined", "query_result_attribution", "derived_from_source_section", "source_section_evidence", "raw_source_snippet", "quote_nature")},
                         "source_freshness_metadata": freshness or result.get("source_freshness_metadata", []),
                         "retail_product_publication_is_creation_metadata": retail_creation_date}}


def public_search_group_key(product):
    """Reusable reference-search identity; None means keep an individual task.

CPU boxed/tray and ordinary GPU OC/color/retail series may share evidence. GPU
chip suffix, finished-product brand, VRAM size and generation remain separate.
The caller must label derived rows shared_evidence and retain original query.
"""
    category, name = product.get("category"), product.get("name", "")
    if category not in {"CPU", "GPU"}:
        return None
    if re.search(r"板\s*U|主板套装|CPU套装|MOTHERBOARD\s+BUNDLE|[+＋]\s*(?:主板|B\d{3}|Z\d{3}|MOTHERBOARD)|\b[2-9]\s*[- ]?PACK\b|[2-9][件颗块]装", name, re.I):
        return None
    canonical_brand = _local_brand(product)
    if not canonical_brand or canonical_brand in {"UNKNOWN", "未知"}:
        return None
    raw = product.get("raw_record") or {}
    if category == "CPU":
        models = _cpu_models(name)
        return (category, canonical_brand, models[0], None, None) if len(models) == 1 else None
    title_models, spec_models = _gpu_models(name), _gpu_models(raw.get("chipset"))
    if len(title_models) > 1 or len(spec_models) > 1 or (title_models and spec_models and title_models != spec_models):
        return None
    models = title_models or spec_models
    capacity = raw.get("memory")
    capacities = [float(capacity)] if isinstance(capacity, (int, float)) and capacity > 0 else _vram(name)
    title_capacities = _vram(name)
    if len(capacities) != 1 or (title_capacities and set(capacities).isdisjoint(title_capacities)):
        return None
    raw_type, title_type = _memory_generation(raw.get("memory_type")), _memory_generation(name)
    if raw_type == "DDR5" and title_type == "GDDR5":
        raw_type = "GDDR5"
    memory_generation = raw_type or title_type
    if not models or not memory_generation or (raw_type and title_type and raw_type != title_type):
        return None
    return category, canonical_brand, models[0], format(capacities[0], "g"), memory_generation


def domestic_cpu_gpu_query(product, *, site_domain=None):
    """Short Chinese-brand/core-model query; site preference belongs to caller.

    Marketing series, colors and ordinary OC labels are deliberately omitted.
    This builds a query only and makes no claim of successful network access.
    """
    category, name = product.get("category"), product.get("name", "")
    if category not in {"CPU", "GPU"}:
        return None
    canonical = _local_brand(product)
    models = _cpu_models(name) if category == "CPU" else _gpu_models(name) or _gpu_models((product.get("raw_record") or {}).get("chipset"))
    if len(models) != 1:
        return None
    chinese = {"INTEL": "英特尔", "AMD": "AMD", "NVIDIA": "英伟达 NVIDIA", "ASUS": "华硕", "MSI": "微星",
               "GIGABYTE": "技嘉", "ASROCK": "华擎", "COLORFUL": "七彩虹", "INNO3D": "映众", "GALAX": "影驰",
               "ZOTAC": "索泰", "GAINWARD": "耕升", "MAXSUN": "铭瑄", "YESTON": "盈通", "SAPPHIRE": "蓝宝石",
               "POWERCOLOR": "撼讯", "XFX": "讯景", "GUNNIR": "蓝戟", "PALIT": "同德 Palit", "PNY": "必恩威 PNY",
               "SPARKLE": "憾讯", "ACER": "宏碁", "MANLI": "万丽", "AXGAMING": "电竞叛客"}.get(canonical, str(product.get("brand") or "").strip())
    if not chinese:
        return None
    model = models[0]
    if category == "CPU":
        if model.startswith("XEON "):
            model = "至强 " + model.removeprefix("XEON ")
        elif canonical == "AMD" and "THREADRIPPER" in _norm(name):
            model = "线程撕裂者 " + ("PRO " if model.endswith("WX") else "") + model
        elif canonical == "AMD" and "RYZEN" in _norm(name):
            model = "锐龙 " + model
        elif model.startswith("ULTRA"):
            model = "酷睿 " + model.replace("ULTRA", "Ultra ").replace("-", " ")
        query = f"{chinese} {model} CPU 价格 报价"
    else:
        raw = product.get("raw_record") or {}
        capacity = raw.get("memory")
        capacities = [float(capacity)] if isinstance(capacity, (int, float)) and capacity > 0 else _vram(name)
        memory = (format(capacities[0], "g") + "GB ") if len(capacities) == 1 else ""
        generation = _memory_generation(raw.get("memory_type")) or _memory_generation(name)
        query = f"{chinese} {model} {memory}{generation + ' ' if generation else ''}显卡 价格 报价"
    if site_domain:
        if not re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}", site_domain):
            raise ValueError("site_domain must be a hostname")
        query += " site:" + site_domain.lower()
    return query
