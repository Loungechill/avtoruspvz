#!/usr/bin/env python3
"""Merge the eleven Autorus YML feeds without filtering products or changing IDs."""
import argparse
import concurrent.futures
import copy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

SOURCES = [
    'avtozapchasti', 'shina', 'lamps', 'multimedia', 'accessories',
    'diski', 'instrument', 'paintshop', 'khozyaystvennyye_tovary',
    'motozapchasti', 'sport',
]
BASE_URL = 'https://static.autorus.ru/feeds/arus_{}.xml'
MAX_BYTES = 512_000_000


def download(name, directory):
    path = directory / (name + '.xml')
    for attempt in range(3):
        try:
            request = urllib.request.Request(BASE_URL.format(name), headers={
                'User-Agent': 'AutorusFeedMerger/1.0', 'Accept-Encoding': 'identity',
            })
            with urllib.request.urlopen(request, timeout=120) as response:
                with path.open('wb') as output:
                    shutil.copyfileobj(response, output, length=1024 * 1024)
            if not path.stat().st_size:
                raise ValueError(f'Empty download: {name}')
            print(f'Downloaded {name}: {path.stat().st_size} bytes', flush=True)
            return path
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def read_header(path):
    """Stop before offers, so the largest feed is never loaded into memory."""
    with path.open('rb') as source:
        parser = ET.iterparse(source, events=('start', 'end'))
        root = shop = None
        for event, element in parser:
            if event != 'start':
                continue
            if root is None:
                root = element
                if root.tag != 'yml_catalog':
                    raise ValueError(f'{path.name}: expected yml_catalog')
            if element.tag == 'shop':
                shop = element
            if element.tag == 'offers':
                if shop is None or shop.find('categories') is None:
                    raise ValueError(f'{path.name}: missing shop/categories')
                return copy.deepcopy(shop)
    raise ValueError(f'{path.name}: missing offers block')


def signature(element):
    return (tuple(sorted(element.attrib.items())), (element.text or '').strip(),
            tuple(signature(child) for child in element))


def offers(path):
    with path.open('rb') as source:
        stack = []
        for event, element in ET.iterparse(source, events=('start', 'end')):
            if event == 'start':
                stack.append(element)
                continue
            if element.tag == 'offer' and len(stack) >= 2 and stack[-2].tag == 'offers':
                yield element
                stack[-2].remove(element)
                element.clear()
            stack.pop()


def product_key(offer):
    url = urlsplit(offer.findtext('url', '').strip())
    return (url.hostname or '', url.path.rstrip('/'))


def merge(paths, output_dir):
    headers = [read_header(path) for path in paths]
    categories, currencies = {}, {}
    for header in headers:
        for tag, container, registry in [
            ('category', 'categories', categories), ('currency', 'currencies', currencies),
        ]:
            for element in header.findall(f'{container}/{tag}'):
                key = element.get('id')
                if not key:
                    raise ValueError(f'{tag} has no id')
                if key in registry and signature(registry[key]) != signature(element):
                    raise ValueError(f'Conflicting {tag} id={key}; not publishing')
                registry.setdefault(key, copy.deepcopy(element))
    # A parent missing in one input may be declared by another input.
    visited = set()

    def visit(key, ancestors):
        if key in ancestors:
            raise ValueError(f'Category cycle: {key}')
        if key in visited:
            return
        if key not in categories:
            raise ValueError(f'Undefined parent category: {key}')
        parent = categories[key].get('parentId')
        if parent:
            visit(parent, ancestors | {key})
        visited.add(key)

    for key in categories:
        visit(key, set())
    if not currencies:
        raise ValueError('Missing currencies')

    output_dir.mkdir(parents=True, exist_ok=True)
    temporary = output_dir / 'feed.xml.part'
    seen = {}
    source_stats = []
    date = datetime.now(ZoneInfo('Europe/Moscow'))
    with temporary.open('wb') as output:
        output.write(('<?xml version="1.0" encoding="UTF-8"?>\n'
                      f'<yml_catalog date="{date:%Y-%m-%d %H:%M}">\n<shop>\n').encode())
        # Preserve the first shop's shared metadata and delivery terms.
        for element in headers[0]:
            if element.tag not in ('categories', 'offers', 'currencies'):
                output.write(ET.tostring(element, encoding='utf-8'))
            elif element.tag == 'currencies':
                output.write(b'<currencies>\n')
                for currency in currencies.values():
                    output.write(ET.tostring(currency, encoding='utf-8'))
                output.write(b'</currencies>\n')
        output.write(b'<categories>\n')
        # Parents precede children, including parents recovered from other inputs.
        emitted = set()

        def emit_category(key):
            if key in emitted:
                return
            parent = categories[key].get('parentId')
            if parent:
                emit_category(parent)
            output.write(ET.tostring(categories[key], encoding='utf-8'))
            emitted.add(key)

        for key in categories:
            emit_category(key)
        output.write(b'</categories>\n<offers>\n')
        for name, path in zip(SOURCES, paths):
            count = added = duplicates = 0
            for offer in offers(path):
                count += 1
                offer_id = offer.get('id')
                if not offer_id:
                    raise ValueError(f'{name}: offer without id')
                key = product_key(offer)
                if not key[0] or not key[1]:
                    raise ValueError(f'{name}: offer {offer_id} has no product URL')
                if offer_id in seen:
                    if seen[offer_id] != key:
                        raise ValueError(f'ID {offer_id} refers to different product URLs')
                    duplicates += 1
                    continue  # First source in SOURCES wins; original ID stays intact.
                for category in offer.findall('categoryId'):
                    if (category.text or '').strip() not in categories:
                        raise ValueError(f'{name}: offer {offer_id} has undefined category')
                if not offer.findall('categoryId'):
                    raise ValueError(f'{name}: offer {offer_id} has no categoryId')
                if offer.findtext('currencyId', '').strip() not in currencies:
                    raise ValueError(f'{name}: offer {offer_id} has undefined currency')
                seen[offer_id] = key
                offer.tail = '\n'
                output.write(ET.tostring(offer, encoding='utf-8'))
                added += 1
            stats = dict(source=BASE_URL.format(name), offers=count, added=added,
                         duplicates=duplicates, bytes=path.stat().st_size)
            source_stats.append(stats)
            print(f'{name}: {count} offers, {added} added, {duplicates} duplicates', flush=True)
        output.write(b'</offers>\n</shop>\n</yml_catalog>\n')
    if not seen:
        raise ValueError('Combined feed has no offers')
    if temporary.stat().st_size > MAX_BYTES:
        raise ValueError('Combined feed exceeds 512 MB; previous release remains current')
    verified = sum(1 for _ in offers(temporary))
    if verified != len(seen):
        raise ValueError('Final XML offer count mismatch')
    with temporary.open('rb') as source:
        digest = hashlib.file_digest(source, 'sha256').hexdigest()
    report = dict(generated_at=date.isoformat(), offers=verified, categories=len(categories),
                  bytes=temporary.stat().st_size, sha256=digest, sources=source_stats,
                  duplicates=sum(s['duplicates'] for s in source_stats))
    temporary.replace(output_dir / 'feed.xml')
    (output_dir / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'sources'},
                     ensure_ascii=False, indent=2), flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-dir', type=Path, help='Use already downloaded source files')
    parser.add_argument('--output-dir', type=Path, default=Path('dist'))
    args = parser.parse_args()
    if args.source_dir:
        merge([args.source_dir / (name + '.xml') for name in SOURCES], args.output_dir)
    else:
        with tempfile.TemporaryDirectory(prefix='autorus-feeds-') as directory:
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                paths = list(pool.map(lambda name: download(name, Path(directory)), SOURCES))
            merge(paths, args.output_dir)


if __name__ == '__main__':
    main()
