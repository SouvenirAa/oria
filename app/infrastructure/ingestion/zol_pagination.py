"""Validate visible ZOL catalog pages; HTTP 200 alone is not success."""
import re
from urllib.parse import urlsplit

from app.infrastructure.ingestion.zol_matching import price_minor


def response_state(body: bytes, status: int, url: str) -> str:
    text = body.decode('gb18030', errors='replace')
    metas = re.findall(r'<meta\b[^>]*>', text, re.I)
    if '/checking' in url or any(re.search(r'refresh', tag, re.I) and
                                       re.search(r'service\.zol\.com\.cn/checking|captcha|/verify', tag, re.I)
                                       for tag in metas):
        return 'verification'
    title = re.search(r'<title[^>]*>(.*?)</title>', text, re.I | re.S)
    if status in (403, 429) or (title and re.search('访问验证|安全验证|验证码|访问过于频繁', title[1])):
        return 'verification'
    if status != 200:
        return 'http_error'
    if not body:
        return 'empty'
    return 'product_page' if re.search(r'id\s*=\s*["\x27]J_PicMode["\x27]', text) else 'unrecognized_page'


def normalize_page(record):
    url = record['url']
    if urlsplit(url).hostname != 'detail.zol.com.cn':
        raise ValueError('Unexpected origin')
    if not record.get('rows'):
        raise ValueError('Empty product list is not a valid terminal page')
    if int(record['pagination'].get('current') or 0) != record['page']:
        raise ValueError('Displayed page number differs from requested page')
    if page_scope(record) == 'archive':
        raise ValueError('Archive page is outside the on-sale collection scope')
    next_url = continuation_url(record)
    if next_url and urlsplit(next_url).hostname != 'detail.zol.com.cn':
        raise ValueError('Unexpected next-page origin')
    output = []
    for item in record['rows']:
        if is_discontinued(item):
            continue
        if not item.get('source_id') or not item.get('name') or not item.get('source_url'):
            raise ValueError('Missing source product identity')
        output.append({**item, 'category': record['category'], 'source': 'zol',
                       'stream': record.get('stream', record['category']),
                       'reference_price_minor': price_minor(item),
                       'captured_at': record['captured_at'], 'source_quote_date': None,
                       'evidence': record.get('evidence')})
    return output


def is_discontinued(item):
    return bool(item.get('discontinued')) or '停产' in str(item.get('reference_price_text') or '') or '停产' in str(item.get('text') or '')


def page_scope(record):
    navigation = record.get('pagination', {})
    if 'historySel' in str(navigation.get('current_class', '')):
        return 'archive'
    scope = record.get('scope') or navigation.get('scope')
    if scope in ('on_sale', 'archive'):
        return scope
    if record.get('rows') and all(is_discontinued(item) for item in record['rows']):
        return 'archive'
    return 'legacy_unknown'


def archive_boundary(record):
    candidates = [link for link in record.get('pagination', {}).get('links', [])
                  if 'historyStart' in (link.get('class') or '').split()
                  and str(link.get('text', '')).isdigit() and int(link['text']) > record['page']]
    if not candidates:
        return None
    first = min(candidates, key=lambda link: int(link['text']))
    return {'page': int(first['text']), 'url': first['url']}


def on_sale_page_count(record):
    boundary = archive_boundary(record)
    if boundary and page_scope(record) != 'archive':
        return boundary['page'] - 1
    listing = record.get('listing') or {}
    count = listing.get('on_sale_page_count')
    if count is not None:
        return int(count)
    counts = re.fullmatch(r'\s*(\d+)\s*/\s*(\d+)\s*', listing.get('page_count_text') or '')
    return int(counts[2]) if counts and page_scope(record) != 'archive' else None


def continuation_url(record):
    navigation = record['pagination']
    count = on_sale_page_count(record)
    if page_scope(record) == 'archive' or (count is not None and record['page'] >= count):
        return None
    if re.search('history', navigation.get('next_class') or '', re.I):
        return None
    # Numeric links can enter the archive at the final on-sale page. Never
    # use the old effective_next fallback or invent a next URL.
    return navigation.get('next')


def summarize_pages(records):
    ordered = sorted(records, key=lambda r: r['page'])
    if not ordered:
        raise ValueError('No captured pages')
    if len({r['category'] for r in ordered}) != 1:
        raise ValueError('Mixed categories')
    if len({r.get('stream', r['category']) for r in ordered}) != 1:
        raise ValueError('Mixed source streams')
    if len({r['page'] for r in ordered}) != len(ordered):
        raise ValueError('Page sequence has duplicates')
    included, excluded_pages, excluded_rows = [], [], []
    terminal_page = None
    for record in ordered:
        reason = 'archive_page' if page_scope(record) == 'archive' else None
        if reason is None and terminal_page is not None:
            reason = f'after_on_sale_terminal_page:{terminal_page}'
        if reason:
            excluded_pages.append({'page': record['page'], 'url': record['url'],
                                   'reason': reason, 'rows': len(record.get('rows', [])),
                                   'evidence': record.get('evidence')})
            continue
        included.append(record)
        for item in record.get('rows', []):
            if is_discontinued(item):
                excluded_rows.append({'page': record['page'], 'source_id': item.get('source_id'),
                                      'source_url': item.get('source_url'), 'reason': 'discontinued_item',
                                      'evidence': record.get('evidence')})
        count = on_sale_page_count(record)
        if continuation_url(record) is None and (count is None or record['page'] >= count):
            terminal_page = record['page']
    ordered = included
    if not ordered:
        return {'category': records[0]['category'], 'stream': records[0].get('stream', records[0]['category']),
                'scope': 'on_sale', 'pages': 0,
                'complete': False, 'unique_products': 0, 'duplicate_rows': 0,
                'with_numeric_reference_price': 0, 'next_url': None,
                'excluded_pages': excluded_pages, 'excluded_rows': excluded_rows}, []
    if [r['page'] for r in ordered] != list(range(1, len(ordered) + 1)):
        raise ValueError('Page sequence has gaps or duplicates')
    for left, right in zip(ordered, ordered[1:]):
        if continuation_url(left) != right['url']:
            raise ValueError('Captured pages do not follow the observed next link')
    rows = [row for record in ordered for row in normalize_page(record)]
    by_id = {r['source_id']: r for r in rows}
    count = on_sale_page_count(ordered[-1])
    complete = continuation_url(ordered[-1]) is None and (count is None or ordered[-1]['page'] >= count)
    boundary = archive_boundary(ordered[-1])
    listing = ordered[-1].get('listing') or {}
    declared = str(listing.get('declared_products') or '')
    return {'category': ordered[0]['category'], 'stream': ordered[0].get('stream', ordered[0]['category']),
            'scope': 'on_sale', 'pages': len(ordered),
            'complete': complete, 'expected_on_sale_pages': count,
            'displayed_page_count_text': listing.get('page_count_text'), 'archive_boundary': boundary,
            'declared_products': listing.get('declared_products'),
            'declared_product_count_matches': len(by_id) == int(declared) if complete and declared.isdigit() else None,
            'unique_products': len(by_id), 'duplicate_rows': len(rows) - len(by_id),
            'with_numeric_reference_price': sum(r['reference_price_minor'] is not None for r in by_id.values()),
            'next_url': continuation_url(ordered[-1]),
            'stop_reason': 'on_sale_archive_boundary' if complete and boundary else 'on_sale_end' if complete else 'missing_active_next' if not continuation_url(ordered[-1]) else 'partial',
            'excluded_pages': excluded_pages, 'excluded_rows': excluded_rows}, list(by_id.values())
