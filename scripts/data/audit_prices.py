"""Offline, per-store audit of the 2026 Wuxi and Shijiazhuang public tables."""
import csv
import hashlib
import html
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / 'data/reports/prices'
RAW = ROOT / '.artifacts/prices'


def normalize(value):
    return ''.join(unicodedata.normalize('NFKC', value).split()).lower()


def wuxi(body, url):
    day = '-'.join(url.split('/')[4:7])  # publication date, not the collection day
    rows = [[html.unescape(re.sub('<[^>]*>', '', cell)).strip()
             for cell in re.findall(r'<td\b[^>]*>(.*?)</td>', row, re.I | re.S)]
            for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', body, re.I | re.S)]
    if rows[0][:5] == ['序号', '商品名称', '规格', '计量单位', '平均价']:
        stores = rows[0][5:]  # A market location is not an individual merchant.
        category = ''
        for row in rows[1:]:
            if not row or row[0].startswith('注'):
                continue
            if not row[0]:
                category = row[1].split('、')[-1]
                continue
            if len(row) != 15 or not row[0].isdigit():
                raise ValueError(row)
            yield '无锡', day, '农贸', category, *row[1:4], stores, row[5:]
        return
    group = re.search(r'月份部分(?:超市)?(.+?)(?:超市)?价格', body)[1]
    stores = rows[0][2:]
    if len(stores) != 5 or rows[1] != ['销售价'] * 5 or len(rows[-1]) != 1:
        raise ValueError(url)
    category = ''
    for row in rows[2:-1]:
        if len(row) == 7:
            category = row.pop(0)
        if not category or len(row) != 6:
            raise ValueError(row)
        yield '无锡', day, group, category, row[0], '', '', stores, row[1:]


def shijiazhuang(body):
    lines = body.splitlines()
    date = re.search(r'采价时间：(\d+年\d+月\d+日)', lines[0])[1]
    day = datetime.strptime(date, '%Y年%m月%d日').date().isoformat()
    food = lines[1].startswith('商品名称')
    start = 9 if food else 7
    stores = [s.strip() for s in ''.join(lines[1:start]).split('|')[3:]]
    if len(stores) != (8 if food else 7) or '促销' not in lines[-3]:
        raise ValueError(lines[0])
    category = ''
    for line in lines[start:-3]:
        row = [s.strip() for s in line.split('|')]
        if food:
            name, spec, unit, *prices = row
            category = '称重' if unit == '元/500克' else '包装'
        else:
            if len(row) == 10:
                label = row.pop(0)
                if label != '^':
                    category = label
            name, spec, *prices = row
            unit = ''
        yield '石家庄', day, '食品' if food else '日用品', category, name, spec, unit, stores, prices


def observations():
    with (REPORT / 'sources.csv').open() as f:
        for source in csv.DictReader(f):
            url = source['url']
            data = (RAW / source['file']).read_bytes()
            if hashlib.sha256(data).hexdigest() != source['sha256']:
                raise ValueError(f'Snapshot changed {url}')
            body = data.decode()
            rows = wuxi(body, url) if url.endswith('.shtml') else shijiazhuang(body)
            for n, (city, day, group, category, name, spec, unit, stores, prices) in enumerate(rows, 1):
                if len(set(stores)) != len(stores) or not name or not category:
                    raise ValueError((url, n))
                for store, raw in zip(stores, prices, strict=True):
                    if raw in ('', '-'):
                        status = 'missing'
                    elif raw.startswith('*') or '促销' in raw or '会员' in raw:
                        status = 'promo'
                    elif re.fullmatch(r'\d+(?:\.\d+)?', raw) and Decimal(raw) > 0:
                        status = 'regular'
                    else:
                        raise ValueError((url, n, raw))
                    yield dict(city=city, channel="农贸" if group == "农贸" else "超市",
                               day=day, group=group, category=category, name=name,
                               spec=spec, unit=unit, store=store, raw=raw, status=status, url=url, row=n)


def item_key(row):
    return tuple(normalize(row[k]) for k in ('city', 'channel', 'name', 'spec', 'unit'))


def aggregate(rows):
    # Identical labels on separate lines may hide different pack sizes.
    lines = defaultdict(set)
    daily = defaultdict(dict)
    categories = defaultdict(set)
    for r in rows:
        item = item_key(r)
        categories[item].add(r['category'])
        lines[item, r['day']].add((r['url'], r['row']))
        if r['status'] == 'regular':
            prices = daily[item, r['store']]
            price = Decimal(r['raw'])
            if r['day'] in prices and prices[r['day']] != price:
                lines[item, r['day']].add(('conflict', 0))
            prices[r['day']] = price
    ambiguous = {item for (item, _), ids in lines.items() if len(ids) > 1}
    ambiguous.update(item for item, labels in categories.items() if len(labels) > 1)
    offers = []
    for (item, store), prices in sorted(daily.items()):
        if item in ambiguous:
            continue
        city, channel, name, spec, unit = item
        amount = median(prices.values()).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        offers.append(dict(city=city, channel=channel, name=name, spec=spec, unit=unit, store=store,
                           dates='|'.join(sorted(prices)), samples=len(prices),
                           median_cny=str(amount), low_sample=len(prices) < 3))
    return offers, ambiguous


def categories_to_review(row):
    return row['channel'] != '超市' or row['unit'] == '元/500克' or row['category'] in {
        '啤酒', '白酒', '鸡尾酒', '奶粉', '小家电', '沐浴露', '护理用品', '卫生巾', '洗发水', '洁面',
    }


def summarize(rows, offers, ambiguous, shortlist):
    rows_by_item = {item_key(r): r for r in rows}
    items = set(rows_by_item)
    prices = defaultdict(dict)
    for offer in offers:
        key = item_key(offer)
        if key in items:
            prices[key][offer['store']] = offer
    stable = {k: [o for o in v.values() if not o['low_sample']] for k, v in prices.items()}
    status = Counter(r['status'] for r in rows)
    dates = sorted({r['day'] for r in rows})
    chains = len({r['store'].split('（')[0] for r in rows})
    return dict(first=dates[0], last=dates[-1], periods=len(dates),
                chains=chains if rows[0]['channel'] == '超市' else '',
                tables=len({r['url'] for r in rows}), stores=len({r['store'] for r in rows}),
                labels=len(items), ambiguous=len(items & ambiguous), regular=status['regular'],
                promo=status['promo'], missing=status['missing'], priced=len(prices),
                multi=sum(len(v) >= 2 for v in prices.values()), offers=sum(map(len, prices.values())),
                stable_offers=sum(map(len, stable.values())), stable_items=sum(bool(v) for v in stable.values()),
                stable_multi=sum(len(v) >= 2 for v in stable.values()),
                size_multi=len(items & shortlist),
                distinct_prices=sum(len({o['median_cny'] for o in v}) >= 2 for v in stable.values()),
                cross_chain=sum(len({o['store'].split('（')[0] for o in v}) >= 2 for v in stable.values())
                if rows[0]['channel'] == '超市' else '')


def write(path, rows):
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def main():
    rows = list(observations())
    offers, ambiguous = aggregate(rows)
    write(RAW / 'price_observations.csv', rows)
    write(RAW / 'median_offers.csv', offers)
    write(RAW / 'ambiguous.csv', [r for r in rows if item_key(r) in ambiguous])
    # A quantity token only indicates a possible size, not a verified SKU.
    size = re.compile(r'\d(?:毫升|千克|公斤|克|升|kg|ml|g|l|片|抽|卷|支|枚|袋|盒|包|瓶)')
    stable = defaultdict(list)
    for offer in offers:
        if not offer['low_sample']:
            stable[item_key(offer)].append(offer)
    candidates = []
    shortlist = set()
    for row in rows:
        key = item_key(row)
        if key in shortlist or len(stable[key]) < 2 or categories_to_review(row):
            continue
        if not size.search(key[2] + key[3]):
            continue
        shortlist.add(key)
        prices = [Decimal(o['median_cny']) for o in stable[key]]
        candidates.append({k: row[k] for k in ('city', 'group', 'category', 'name', 'spec', 'unit')}
                          | dict(stores=len(prices), min_cny=min(prices), max_cny=max(prices),
                                 example_source=row['url']))
    write(RAW / 'shortlist.csv', candidates)
    results = []
    for city, channel in sorted({(r['city'], r['channel']) for r in rows}):
        local = [r for r in rows if r['city'] == city and r['channel'] == channel]
        field = 'category' if channel == '农贸' else 'group'
        for group in ['全部', *sorted({r[field] for r in local})]:
            subset = [r for r in local if group in ('全部', r[field])]
            results.append(dict(city=city, channel=channel, group=group,
                                **summarize(subset, offers, ambiguous, shortlist)))
    write(REPORT / 'coverage.csv', results)


if __name__ == '__main__':
    main()
