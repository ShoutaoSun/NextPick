"""Offline, read-only audit of the pinned ShopSimulator task file. No network or Redis."""
import csv
import gzip
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / '.artifacts/dataset-check'
REPORT = ROOT / 'data/reports/shopsimulator'
SOURCE = LOCAL / 'shop.json.gz'
# Match complete leaf names. Parent labels include unrelated products.
TARGET_LEAVES = {
    '咖啡液', '胶囊咖啡', '茶粉/茶膏/茶精/茶液/茶蜜',
    '再加工茶/配方茶/调味茶', '其他酒类', '伏特加/Vodka',
    '学生/成人/中老年羊奶粉', '奶精炼乳', '烘焙馅料',
    '复合调味汁/冷泡汁/糟卤类', '人造肉/植物肉速食',
    '洗衣凝珠'
}
SUSPECT = re.compile('勿拍|不要拍|禁止拍|补差价|补邮费|运费专拍|测试链接|定金链接|空链接|不发货')
UNIT = re.compile(r'\d+(?:[.]\d+)?\s*(?:毫升|公升|升|千克|公斤|克|斤|磅|枚|杯|粒|颗|片|袋|盒|瓶|包|罐|条|支|个|ml|kg|g|l)', re.I)


def present(v):
    return bool(v.strip()) if isinstance(v, str) else v is not None and v not in ([], {})


def positive(n):
    return type(n) in (int, float) and math.isfinite(n) and n > 0


def image(url):
    return isinstance(url, str) and url.startswith('https://img.alicdn.com/')


def write_csv(path, rows):
    with path.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def inspect(p, titles):
    leaf = p['category'].split('›')[-1]
    axes = p['customization_options']
    opts = [o for group in axes.values() for o in group]
    prices = p['pricing']
    values = [o['price'] for o in opts if positive(o.get('price'))]
    valid = bool(prices) and all(map(positive, prices))
    bounds = valid and bool(values) and (min(prices),max(prices)) == (min(values),max(values))
    ids = [o.get('asin') for o in opts]
    flags = []
    if not p['title'].strip() or not valid or not any(map(image, p['images'])):
        flags.append('名称、正价或图链缺失')
    if leaf == '人造肉/植物肉速食':
        flags.append('速食类目混杂')
    if leaf in ('其他酒类', '伏特加/Vodka'):
        flags.append('酒类单独确认')
    if re.search('减肥|瘦身|降糖|降压|通便|排毒|增高|保健|助眠|纤润|降血|调理|祛湿', p['title']):
        flags.append('功效表述')
    if len(axes) != 1:
        flags.append('非单维选项')
    if not bounds:
        flags.append('标价与选项极值不齐')
    if not opts or len(opts) != len(values) or not all(ids) or len(ids) != len(set(ids)):
        flags.append('选项价格或标识异常')
    if any(not o.get('is_available') or not o.get('value') for o in opts):
        flags.append('选项不可用或无名称')
    if SUSPECT.search(p['title']) or any(SUSPECT.search(o.get('value') or '') for o in opts):
        flags.append('非售卖提示')
    if titles[p['title']] > 1:
        flags.append('同名多记录')
    units = bool(UNIT.search(p['title'])) or all(UNIT.search(o.get('value') or '') for o in opts)
    if not units or not opts:
        flags.append('未充分识别数量单位')
    if leaf in TARGET_LEAVES:
        decision = '复核' if flags else '候选'
    elif '婴童营养品' in p['category']:
        decision = '排除'
        flags = ['婴童营养品']
    elif leaf == '手部防护用品' and re.search('家务|厨房|洗碗|洗衣|清洁',p['title']):
        decision,flags = '复核',['可能为家务手套']
    else:
        decision,flags = '排除',['非首期消费品类']
    return dict(asin=p['asin'], tag=p['tag'], decision=decision, reason='、'.join(flags),
                domain_zh=p['domain_zh'], category=p['category'],
                title=p['title'], shop=p['shop_name'], low=min(prices,default=None), high=max(prices,default=None),
                axes=len(axes), options=len(opts), images=sum(map(image,p['images'])),
                option_images=sum(image(o.get('image')) for o in opts), matched=bounds,
                basic=bool(p['title'].strip() and any(map(positive,prices)) and any(map(image,p['images']))))


def main():
    REPORT.mkdir(parents=True, exist_ok=True)
    with gzip.open(SOURCE,'rt',encoding='utf8') as f:
        data = json.load(f)
    titles = Counter(p['title'] for p in data)
    rows = [inspect(p,titles) for p in data]
    assert len({r['asin'] for r in rows}) == len(data)
    scope = [i for i,r in enumerate(rows) if r['decision']!='排除']
    groups = {'全部': range(len(data)), '目标范围':scope}
    for d in ['候选','复核','排除']:
        groups[d] = [i for i,r in enumerate(rows) if r['decision']==d]
    for decision,key in [('候选','candidates'),('复核','review'),('排除','excluded')]:
        write_csv(LOCAL/(key+'.csv'),[rows[i] for i in groups[decision]])
    # Keep task answers and profiles out of retrieval inputs.
    for tag in ('train','eval'):
        with (LOCAL/f'candidates_{tag}.jsonl').open('w',encoding='utf8') as f:
            for i in groups['候选']:
                if data[i]['tag']==tag:
                    product = {k:v for k,v in data[i].items() if k not in ('user_persona','instructions','tag')}
                    f.write(json.dumps(product,ensure_ascii=False)+'\n')
    tree = defaultdict(Counter)
    for r in rows:
        parts=r['category'].split('›')
        for depth in range(1,len(parts)+1):
            c=tree[(r["domain_zh"], tuple(parts[:depth]))]
            c['总数']+=1
            c[r['decision']]+=1
            c[r['tag']]+=1
            c['名称正价图链']+=r['basic']
            c['本层终止']+=depth==len(parts)
    counts=[]
    for (domain, path), c in sorted(tree.items()):
        levels = {f'{n}级类目': path[i] if i < len(path) else ''
                  for i, n in enumerate('一二三四')}
        counts.append({'原始领域': domain, **levels, '层级':len(path),'完整路径':'›'.join(path),**{k:c[k] for k in
                       ['总数','本层终止','候选','复核','排除','名称正价图链','train','eval']}})
    assert sum(r['本层终止'] for r in counts)==len(rows)
    write_csv(REPORT/'categories.csv',counts)
    stats={'sha256':hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
           'levels':Counter(len(path) for _, path in tree),'domains':Counter(p['domain_zh'] for p in data),
           'review_flags':Counter(k for i in groups['复核'] for k in rows[i]['reason'].split('、'))}
    fields=[]
    for name,indices in groups.items():
        ps=[data[i] for i in indices]
        rs=[rows[i] for i in indices]
        inst=[x for p in ps for x in p['instructions']]
        personas=[p['user_persona'] for p in ps if p.get('user_persona')]
        keys=[p['用户ID'].strip(' ,') for p in personas if p.get('用户ID')]
        options=[o for p in ps for axis in p['customization_options'].values() for o in axis]
        split_ids={t:{p['user_persona']['用户ID'].strip(' ,') for p in ps if p['tag']==t and p.get('user_persona',{}).get('用户ID')} for t in ('train','eval')}
        stats[name]=dict(shared_persona_ids=len(split_ids['train'] & split_ids['eval']),
            distinct_option_ids=len({o['asin'] for o in options if o.get('asin')}),
            positive_options=sum(positive(o.get('price')) for o in options),
            image_options=sum(image(o.get('image')) for o in options),
            quantity_in_option=sum(bool(UNIT.search(o.get('value') or '')) for o in options),
            positives=sum(all(map(positive,p['pricing'])) for p in ps),
            n=len(ps),split=Counter(p['tag'] for p in ps),basic=sum(r['basic'] for r in rs),
            unique_titles=len(set(p['title'] for p in ps)),same_description=sum(p['title']==p['full_description'] for p in ps),
            multi_price=sum(len(set(p['pricing']))>1 for p in ps),axes=Counter(r['axes'] for r in rs),
            matched=sum(r['matched'] for r in rs),options=sum(r['options'] for r in rs),
            with_option_image=sum(r['option_images']>0 for r in rs),images=sum(r['images'] for r in rs),
            instructions=len(inst),target_matches=sum(p['asin']==x['asin'] for p in ps for x in p['instructions']),
            personas=len(personas),persona_ids=len(set(keys)),persona_split=Counter(p['tag'] for p in ps if p.get('user_persona')),
            primary_categories=Counter(r['category'].split('›')[0] for r in rs))
        for part,records in [('商品',ps),('指令',inst),('画像',personas),('选项',options)]:
            for key in sorted({k for x in records for k in x}):
                nonempty=sum(present(x.get(key)) for x in records)
                fields.append(dict(scope=name,section=part,field=key,total=len(records),
                    present=sum(key in x for x in records),nonempty=nonempty,coverage=round(nonempty/len(records),5)))
    write_csv(REPORT/'fields.csv',fields)
    (REPORT/'summary.json').write_text(json.dumps(stats,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    print(json.dumps(stats,ensure_ascii=False))


if __name__=='__main__':
    main()
