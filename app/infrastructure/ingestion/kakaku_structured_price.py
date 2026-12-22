"""Read a primary Kakaku Product's advertised minimum from saved public HTML."""

from decimal import Decimal, InvalidOperation
from hashlib import sha256
from html import unescape
import json
import re
from urllib.parse import urlsplit, urlunsplit


def product_url(value):
    parsed = urlsplit(str(value or ''))
    if parsed.scheme not in {'http', 'https'} or parsed.hostname not in {'kakaku.com', 'www.kakaku.com'} or not re.fullmatch(r'/item/K\d+/', parsed.path):
        return None
    return urlunsplit(('https', 'kakaku.com', parsed.path, '', ''))


def parse_product_html(blob, request_url):
    """Return one explicitly related Product/Offer; reject lists and ambiguity."""
    url = product_url(request_url)
    if not url:
        return []
    header = blob[:12000].decode('ascii', errors='ignore')
    charset = re.search(r'charset\s*=\s*["\x27]?([\w-]+)', header, re.I)
    name = charset[1].lower() if charset else 'utf-8'
    encoding = 'cp932' if name in {'shift_jis', 'shift-jis', 'sjis', 'cp932'} else 'utf-8'
    html = blob.decode(encoding, errors='replace')
    titles = re.findall(r'<title\b[^>]*>(.*?)</title>', html, re.I | re.S)
    if len(titles) != 1:
        return []
    html_title = unescape(re.sub(r'<[^>]*>', '', titles[0])).strip()
    title = re.sub(r'\s*価格比較\s*[-｜|]\s*価格\.com\s*$', '', html_title).strip()
    found = []
    for index, match in enumerate(re.finditer(r'<script\b[^>]*type\s*=\s*["\x27]application/ld\+json["\x27][^>]*>(.*?)</script>', html, re.I | re.S)):
        try:
            data = json.loads(match[1].strip())
        except (ValueError, TypeError):
            continue
        nodes = data if isinstance(data, list) else data.get('@graph', [data]) if isinstance(data, dict) else []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            types = node.get('@type')
            if 'Product' not in ([types] if isinstance(types, str) else types or []):
                continue
            if product_url(node.get('url')) != url or not node.get('name'):
                continue
            offer = node.get('offers')
            if not isinstance(offer, dict) or offer.get('priceCurrency') != 'JPY':
                continue
            key = 'lowPrice' if offer.get('@type') == 'AggregateOffer' else 'price' if offer.get('@type') == 'Offer' else None
            if not key or offer.get('availability') in {'https://schema.org/OutOfStock', 'http://schema.org/OutOfStock'}:
                continue
            try:
                amount = Decimal(str(offer[key]))
            except (KeyError, InvalidOperation):
                continue
            if not amount.is_finite() or amount <= 0 or offer.get('offerCount') in (0, '0'):
                continue
            found.append({'title': title, 'url': url,
                          'snippet': 'JSON-LD 主商品：' + str(node['name']) + '\n主商品聚合最低参考价 JPY ' + format(amount, 'f'),
                          'query_index': None, 'rank': 1, 'derived_from_source_section': True,
                          'reference_price_type': 'comparison_min', 'evidence_kind': 'public_http_structured_reference',
                          'quote_nature': 'foreign_product_advertised_minimum; shipping, taxes and merchant availability not verified',
                          'is_current_price_verified': False,
                          'source_section_evidence': {'script_index': index, 'json_pointer': '/offers/' + key,
                                                      'primary_product_name': node['name'], 'primary_product_url': node['url'],
                                                      'native_amount': str(offer[key]), 'currency': 'JPY',
                                                      'raw_body_sha256': sha256(blob).hexdigest(),
                                                      'binding': 'primary_Product_URL_equals_requested_single_product_URL',
                                                      'encoding': encoding, 'raw_html_title': html_title}})
    return found if len(found) == 1 else []
