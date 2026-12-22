"""Evidence-preserving fan package quantities and derived reference prices.

Only CaseFan prices are eligible: fans included in a complete CPU cooler do not
turn the cooler into a multipack of separately priced case fans.
"""

from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import re
import unicodedata
from urllib.parse import urlsplit


_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
       "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_NUMBER = r"(?:\d{1,2}|[一二两三四五六七八九十])"


def _number(value):
    return int(value) if value.isdigit() else _CN[value]


def fan_package_quantity(title, *, structured_quantity=None):
    """Return quantity with its evidence, retaining conflicting/unclear units."""
    text = unicodedata.normalize("NFKC", str(title or "")).upper()
    claims = []
    mixed = re.search(rf"({_NUMBER})\s*(?:正叶?|正向)\s*[+、/和与]?\s*({_NUMBER})\s*(?:反叶?|反向)", text)
    if not mixed:
        mixed = re.search(rf"({_NUMBER})\s*(?:反叶?|反向)\s*[+、/和与]?\s*({_NUMBER})\s*(?:正叶?|正向)", text)
    if mixed:
        claims.append({"quantity": _number(mixed[1]) + _number(mixed[2]),
                       "kind": "mixed_blades_title", "text": mixed[0]})
    for pattern in (
        rf"(?<![A-Z0-9])({_NUMBER})\s*[- ]?\s*PACKS?\b",
        r"(?<![A-Z0-9])(\d{1,2})\s*PK(?![A-Z0-9])",
        r"(?<![A-Z0-9])(\d{1,2})ER[- ]?PACK\b",
        r"(?<![A-Z0-9])(\d{1,2})\s+STÜCK\b",
        rf"\bPACK\s+OF\s+({_NUMBER})(?!\d)",
        rf"\bPACK[ \t]+({_NUMBER})(?![A-Z0-9.,])",
        rf"(?<![A-Z0-9])({_NUMBER})\s*[- ]?\s*(?:FAN|PCS)\s*PACK\b",
        rf"({_NUMBER})\s*(?:[联连](?:包|装)|(?:只|个|枚|颗|件)(?:套装|装)|只一套)",
        rf"(?<!\d)({_NUMBER})\s*X\s*[联连](?:包|装)",
        rf"(?<!\d)({_NUMBER})[- ]*IN[- ]*1(?!\d)",
        rf"(?:^|\s|/)X({_NUMBER})(?:\b|联)",
        rf"[*×]({_NUMBER})(?!\d)",
        r"(?<![A-Z0-9])(\d{1,2})\s*[X×]\s*\d{2,3}\s*MM\s+FANS?\b",
    ):
        for match in re.finditer(pattern, text):
            if match[1] == "1" and re.search(rf"{_NUMBER}[- ]*IN[- ]*$", text[:match.start()]):
                continue
            claims.append({"quantity": _number(match[1]),
                           "kind": "package_title", "text": match[0]})
    if re.search(r"单只|单个|单包|SINGLE\s*PACK", text):
        claims.append({"quantity": 1, "kind": "single_title", "text": "explicit_single"})
    for phrase, quantity in (("TWIN PACK", 2), ("TRIPLE PACK", 3), ("DUAL PACK", 2),
                             ("TWIN FAN PACK", 2), ("TRIPLE FAN PACK", 3), ("DUAL FAN PACK", 2)):
        if phrase in text:
            claims.append({"quantity": quantity, "kind": "package_title", "text": phrase})
    if "双颗包" in text:
        claims.append({"quantity": 2, "kind": "package_title", "text": "双颗包"})
    if "SX2-PP" in text and "NF-A" in text:
        claims.append({"quantity": 2, "kind": "manufacturer_confirmed_model_package",
                       "text": "SX2-PP", "source_url": "https://www.noctua.at/en/products/nf-a14x25-g2-pwm-sx2-pp"})
    if type(structured_quantity) is int and 1 <= structured_quantity <= 100:
        claims.append({"quantity": structured_quantity,
                       "kind": "raw_record.quantity", "text": str(structured_quantity)})
    integrated = bool(re.search(r"(?:三|3)\s*(?:联一体|合一一体)|一体式.*(?:三|3).*风扇|(?:三|3)个一体", text))
    if integrated:
        claims.append({"quantity": 3, "kind": "integrated_three_fan_title_user_authorized_average",
                       "text": "explicit_three_fan_integrated_component"})
    counts = {claim["quantity"] for claim in claims}
    unknown_package = not counts and bool(re.search(r"套包|套装|组合装|组合包|\b(?:STARTER\s+)?KIT\b", text))
    return {
        "quantity": next(iter(counts)) if len(counts) == 1 else (1 if not counts and not unknown_package else None),
        "claims": claims,
        "quantity_status": "conflicting" if len(counts) > 1 else ("unknown_package_quantity" if unknown_package else ("explicit" if counts else "unmarked_single_assumption")),
        "mixed_blades": bool(mixed),
        "sellable_unit": "integrated_three_fan_component" if integrated else "fan_package",
    }


def _fan_excerpt_identity_tokens(value):
    text = unicodedata.normalize("NFKC", str(value or "")).upper()
    text = re.split(r"\s+(?:AB|FROM)\s+|\s+[|｜]\s+|\s+-\s+NEWEGG\.COM", text, maxsplit=1)[0]
    text = re.sub(r"(\d+)\s*MM\b", r"\1", text)
    optional = set("FAN FANS CASE PC SILENT PWM ARGB RGB REVERSE BLADE WHITE BLACK EDITION".split())
    return set(re.findall(r"[A-Z0-9]+", text)) - optional


def fan_primary_price_excerpt(result, title=None):
    """Retain only a product-page excerpt before its first visible price."""
    parsed = urlsplit(str((result or {}).get("url") or ""))
    host = (parsed.hostname or "").lower()
    retail = host in {"newegg.com", "www.newegg.com"} and re.search(r"/p/[A-Z0-9-]+/?$", parsed.path, re.I)
    comparison = ((host in {"geizhals.de", "www.geizhals.de"} and re.fullmatch(r"/[^/]+-a\d+\.html", parsed.path))
                  or (host in {"idealo.de", "www.idealo.de"} and re.fullmatch(r"/preisvergleich/OffersOfProduct/\d+_-[^/]+\.html", parsed.path)))
    if not (retail or comparison):
        return None
    snippet = str((result or {}).get("snippet") or "")
    field = "snippet"
    raw = (result or {}).get("raw_source_snippet")
    section = (result or {}).get("source_section_evidence") or {}
    if raw and comparison:
        if (not (result or {}).get("derived_from_source_section")
                or section.get("parent_url") != parsed.geturl()
                or sha256(raw.encode("utf-8")).hexdigest() != section.get("raw_snippet_sha256")):
            return None
        snippet, field = raw, "raw_source_snippet"
    money = re.search(r"(?:US\s*)?[$£€¥￥]\s*\d|\d[\d,.]*\s*[$£€¥￥]", snippet, re.I)
    if not money and retail:
        return None
    excerpt = snippet[:money.start()] if money else snippet
    if re.search(r"\b(?:RELATED|RECOMMENDED|SIMILAR|CUSTOMERS ALSO|YOU MAY ALSO|ADD TO CART)\b|相关推荐|猜你喜欢|相似商品", excerpt, re.I):
        return None
    if comparison:
        required = _fan_excerpt_identity_tokens(title or (result or {}).get("title"))
        if len(required) < 2:
            return None
        for segment in re.split(r"\.\.\.|…", excerpt):
            if required <= _fan_excerpt_identity_tokens(segment):
                start = snippet.index(segment)
                return {"text": segment, "snippet_span": [start, start + len(segment)],
                        "source_field": field, "source_url": parsed.geturl()}
        return None
    return {"text": excerpt, "snippet_span": [0, len(excerpt)], "source_field": field, "source_url": parsed.geturl()}


def source_fan_package_quantity(title, result=None):
    """Use an omitted pack count only when the priced excerpt repeats the model."""
    source = fan_package_quantity(title)
    if source["quantity_status"] != "unmarked_single_assumption":
        return source
    parsed = urlsplit(str((result or {}).get("url") or ""))
    if ((parsed.hostname or "").lower() in {"walmart.com", "www.walmart.com"}
            and re.fullmatch(r"/ip/[^/]+/\d+/?", parsed.path)):
        url_units = fan_package_quantity(parsed.path.replace("-", " "))
        snippet_units = fan_package_quantity((result or {}).get("snippet", ""))
        if (url_units["quantity_status"] == snippet_units["quantity_status"] == "explicit"
                and url_units["quantity"] == snippet_units["quantity"]):
            url_units["explicit_product_url_package_evidence"] = {
                "url": parsed.geturl(), "quantities": [url_units["quantity"]]}
            for claim in url_units["claims"]:
                claim["kind"] = "corroborated_product_url_package"
            return url_units
    excerpt = fan_primary_price_excerpt(result, title)
    if not excerpt:
        return source
    title_tokens = _fan_excerpt_identity_tokens(title)
    if (len(title_tokens) < 2
            or not any(re.search(r"[A-Z]", token) and re.search(r"\d", token) for token in title_tokens)
            and not (len(title_tokens) >= 3 and any(token.isdigit() for token in title_tokens))):
        return source
    if not title_tokens <= _fan_excerpt_identity_tokens(excerpt["text"]):
        return source
    units = fan_package_quantity(excerpt["text"])
    if units["quantity_status"] not in {"explicit", "conflicting"}:
        return source
    for claim in units["claims"]:
        claim["kind"] = "primary_product_price_excerpt"
    units["primary_product_quantity_evidence"] = excerpt
    return units


def normalize_fan_reference_price(product, source, price_minor=None):
    """Scale an observed package price to the local product's package quantity.

    The result is a derived reference, not evidence of an independently available
    single-fan listing. Accessories/controllers remain included in the average.
    """
    if product.get("category") != "CaseFan":
        return {"applicable": False, "reason": "only_case_fan_packages_are_divided"}
    amount = price_minor if price_minor is not None else source.get("reference_price_minor")
    raw = product.get("raw_record") or {}
    local = fan_package_quantity(product.get("name"), structured_quantity=raw.get("quantity"))
    source_quantity = None
    for parameter in source.get("list_parameters") or []:
        if parameter.get("label") in {"风扇数量", "风扇个数", "产品数量", "包装数量"}:
            match = re.search(r"\d{1,2}", parameter.get("value", ""))
            if match:
                source_quantity = int(match[0])
                break
    source_title = source.get("name") or source.get("source_name") or source.get("title")
    remote = (fan_package_quantity(source_title, structured_quantity=source_quantity)
              if source_quantity is not None else source_fan_package_quantity(source_title, source))
    if source_quantity is not None:
        for claim in remote["claims"]:
            if claim["kind"] == "raw_record.quantity":
                claim["kind"] = "zol_visible_parameter_fan_quantity"
    result = {"applicable": True, "local": local, "source": remote,
              "observed_package_price_minor": amount,
              "controller_and_accessories": "included_in_package_average_no_deduction"}
    if type(amount) is not int or amount <= 0:
        return {**result, "status": "needs_review", "reason": "no_positive_integer_package_price"}
    if any(item["quantity"] is None for item in (local, remote)):
        return {**result, "status": "needs_review", "reason": "conflicting_quantity"}
    adjusted = int((Decimal(amount) * local["quantity"] / remote["quantity"])
                   .quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    derived = local["quantity"] != remote["quantity"]
    return {**result, "status": "quantity_adjusted" if derived else "quantity_aligned",
            "local_package_price_minor": adjusted,
            "per_fan_reference_price_minor": int((Decimal(amount) / remote["quantity"])
                                                  .quantize(Decimal("1"), rounding=ROUND_HALF_UP)),
            "ratio_numerator": local["quantity"], "ratio_denominator": remote["quantity"],
            "rounding": "half_up_to_minor_unit",
            "price_nature": "derived_package_average_reference" if derived else "observed_same_quantity_reference",
            "independent_single_fan_offer_verified": False,
            "integrated_component_average_user_authorized": any(item["sellable_unit"] == "integrated_three_fan_component" for item in (local, remote)),
            "reason": "mixed_standard_reverse_blades_average" if remote["mixed_blades"] else "package_quantity_scaling"}
