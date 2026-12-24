"""Build a local draft catalog without publishing prices or changing Redis."""
import csv
import hashlib
import json
import re
from collections import defaultdict
from decimal import Decimal
from html import escape
from pathlib import Path

if __package__:
    from .audit_prices import ROOT, RAW, item_key, normalize, write
else:
    from audit_prices import ROOT, RAW, item_key, normalize, write

REPORT = ROOT / 'data/reports/catalog'
LOCAL = ROOT / '.artifacts/catalog'
SIZE = re.compile(r'(\d+(?:\.\d+)?)(毫升|千克|公斤|克|升|kg|ml|g|l|片|抽|卷|支|枚|袋|盒|包|瓶)(?:[*×x](\d+))?')


def read(path):
    with path.open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


def size_of(text):
    """Parse one explicit pack. Leave totals with nested sizes and gifts for review."""
    text = normalize(text)
    # Only collapse a stated total when the inner pack independently agrees.
    nested = re.search(r'(\d+(?:\.\d+)?(?:克|g|ml|l|毫升))\(([^()]+)\)(?:/盒|/袋)?$', text)
    if nested:
        total = size_of(nested[1])
        inner = re.sub(r'^(\d+)条[*×](\d+克)$', r'\2*\1', nested[2])
        pack = size_of(inner)
        if (total and pack and pack['count'] > 1 and total['unit'] == pack['unit']
                and Decimal(total['total']) == Decimal(pack['total'])):
            return pack
        return None
    matches = list(SIZE.finditer(text))
    if len(matches) != 1:
        return None
    m = matches[0]
    if re.search(r'[*×+]|\d+入|赠', text[m.end():]) or re.search(r'\d+[*×x]$', text[:m.start()]):
        return None
    number, unit, count = m.groups()
    amount = Decimal(number)
    if unit in ('升', 'l', 'kg', '千克', '公斤'):
        amount *= 1000
    if unit in ('升', 'l', 'ml', '毫升'):
        unit = 'ml'
    if unit in ('g', '克', 'kg', '千克', '公斤'):
        unit = 'g'
    if amount <= 0 or int(count or 1) <= 0:
        return None
    return dict(each=str(amount), unit=unit, count=int(count or 1),
                total=str(amount * int(count or 1)))


def match_titles(row, source):
    # Keep original flavor and product line. Substring hits are review leads only.
    text = normalize(row['name'])
    m = SIZE.search(text)
    stem = text[:m.start()] if m else text
    if len(stem) < 4:
        return []
    return [a for a, title in source.items() if stem in title]


def build():
    LOCAL.mkdir(parents=True, exist_ok=True)
    train = ROOT / '.artifacts/dataset-check/candidates_train.jsonl'
    products = {p['asin']: p for p in map(json.loads, train.read_text().splitlines())}
    titles = {a: normalize(p['title']) for a, p in products.items()}
    photos = {r['name']: r for r in read(REPORT / 'photos.csv')}
    links = {normalize(r['name']): r for r in read(REPORT / 'links.csv')}
    market = {item_key(r): r for r in read(RAW / "price_observations.csv") if r["channel"] == "农贸"}
    rows = {item_key(r | {'channel': '超市'}): r for r in read(RAW / 'shortlist.csv')}
    offers = defaultdict(list)
    for o in read(RAW / 'median_offers.csv'):
        if o['low_sample'] != 'False':
            continue
        key = item_key(o)
        if o['channel'] == '农贸':
            rows[key] = market[key]
        offers[key].append({k: o[k] for k in ('store', 'median_cny', 'dates')})

    catalog, leads = [], []
    for key, r in sorted(rows.items()):
        city, channel, name, spec, unit = key
        reference = channel == '农贸'
        entry = dict(id=hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16],
                     city=city, channel=channel, name=r['name'], spec=r['spec'], unit=r['unit'],
                     source_category=r['category'], offers=offers[key],
                     example_source=r.get('example_source') or r['url'],
                     size=None, image=None, image_kind=None, shop=None)
        if reference:
            if name in photos:
                photo = photos[name]
                path = ROOT / 'src/client' / photo['image'].lstrip('/')
                if hashlib.sha256(path.read_bytes()).hexdigest() != photo['sha256']:
                    raise ValueError(path)
                entry['image'] = photo['image']
                entry['image_kind'] = photo['kind']
        else:
            entry['size'] = size_of(name + spec)
            for asin in match_titles(r, titles):
                product = products[asin]
                link = links.get(name) if city == '无锡' else None
                approved = link and link['asin'] == asin
                if approved:
                    opts = [o for values in product['customization_options'].values() for o in values
                            if o['asin'] == link['option_asin'] and o['value'] == link['option']]
                    if len(opts) != 1 or not entry['size'] or size_of(product['title']) != entry['size']:
                        raise ValueError(link)
                    entry['shop'] = dict(asin=asin, option_asin=link['option_asin'],
                                         domain=product['domain_zh'], category=product['category'])
                leads.append(dict(name=r['name'], spec=r['spec'], asin=asin, title=product['title'],
                                  status='人工关联' if approved else '未关联', image=product['images'][0]))
        catalog.append(entry)
    if sum(bool(c['image']) for c in catalog) != len(photos) or sum(bool(c['shop']) for c in catalog) != len(links):
        raise ValueError('Photo or product mapping missing or duplicated')
    write(LOCAL / 'title_matches.csv', leads)
    write(LOCAL / 'size_review.csv', [
        {k: c[k] for k in ('city', 'name', 'spec', 'example_source')}
        for c in catalog if c['channel'] == '超市' and not c['size']])
    (LOCAL / 'catalog.jsonl').write_text(''.join(json.dumps(c, ensure_ascii=False) + '\n' for c in catalog))
    summary = []
    for city, channel in sorted({(c['city'], c['channel']) for c in catalog}):
        group = [c for c in catalog if (c['city'], c['channel']) == (city, channel)]
        summary.append(dict(city=city, channel=channel, items=len(group), offers=sum(len(c['offers']) for c in group),
                            sizes=sum(bool(c['size']) for c in group), links=sum(bool(c['shop']) for c in group),
                            examples=sum(bool(c['image']) for c in group)))
    write(REPORT / 'summary.csv', summary)
    preview(catalog)


def preview(catalog):
    cards = []
    for c in catalog:
        if c['image']:
            src = '../../src/client' + c['image']
            label = '品类示意 · 市场参考'
        elif c['shop']:
            src = '../photos/' + c['shop']['asin'] + '.jpg'
            if not (LOCAL / src).exists():
                continue
            label = '包装核对 · 仅本地'
        else:
            continue
        if len(c['offers']) < 2:
            raise ValueError(c['name'])
        prices = sorted(c['offers'], key=lambda o: Decimal(o['median_cny']))
        details = ''.join(f"<li>{escape(o['store'])}　¥{o['median_cny']}</li>" for o in prices)
        cards.append(f"""<article><img src="{src}" alt="{escape(c['name'])}">
        <small>{label}</small><h2>{escape(c['name'])}</h2>
        <b>¥{prices[0]['median_cny']} – {prices[-1]['median_cny']}</b> {escape(c['unit'].removeprefix('元'))}
        <details><summary>查看 {len(prices)} 处报价</summary><ul>{details}</ul></details></article>""")
    (LOCAL / 'preview.html').write_text("""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>NextPick · 配图核对</title>
    <style>body{background:#faf9f6;color:#19372d;font:15px/1.6 system-ui;margin:5% auto;width:90%;max-width:1120px}
    main{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(230px,100%),1fr));gap:22px;align-items:start}
    article{background:white;padding:14px;border-radius:18px}img{width:100%;aspect-ratio:1;object-fit:cover;border-radius:12px}
    small,summary{color:#557268}h2{font-size:19px;margin:6px 0}b{color:#ad402b}summary{cursor:pointer;margin-top:10px}
    ul{padding:0;list-style:none;font-size:13px}</style><h1>NextPick　无锡选品样册</h1>
    <p>2026 年历史中位价 · 农贸取 11 月，超市取 9 至 11 月。图片供核对，非门店实拍。</p><main>"""
        + ''.join(cards) + '</main></html>')


if __name__ == '__main__':
    build()
