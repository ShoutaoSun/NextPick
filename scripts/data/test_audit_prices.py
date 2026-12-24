"""Unit tests with synthetic inputs, independent of local government snapshots."""
from scripts.data.audit_prices import aggregate, wuxi


def quote(day, price, store='甲', status='regular', row=1):
    return dict(city='无锡', channel='超市', day=str(day), category='常温奶', name='牛奶',
                spec='250 ml', unit='元/盒', store=store, raw=price, status=status,
                url='table', row=row)


def test_store_median_excludes_promos_missing_and_repeated_observations():
    rows = [quote(1, '3'), quote(1, '3'), quote(2, '5'), quote(3, '7'),
            quote(4, '*1', status='promo'), quote(5, '-', status='missing'),
            quote(1, '3.01', '乙'), quote(2, '4', '乙')]
    offers, ambiguous = aggregate(rows)
    assert not ambiguous
    assert {o['store']: (o['median_cny'], o['low_sample']) for o in offers} == {
        '甲': ('5.00', False), '乙': ('3.51', True)}


def test_conflicts_are_quarantined_but_different_sizes_are_distinct():
    rows = [quote(1, '3'), quote(1, '6', row=2), quote(2, '4'),
            quote(1, '9', row=3) | {'spec': '1L'}]
    offers, ambiguous = aggregate(rows)
    assert len(ambiguous) == 1
    assert [o['spec'] for o in offers] == ['1l']


def test_market_average_is_never_used_as_a_store():
    header = ['序号', '商品名称', '规格', '计量单位', '平均价', *map(str, range(10))]
    rows = [header, ['', '一、粮食'], ['1', '米', '一级', '元/袋', '99', *['5'] * 10]]
    body = ''.join('<tr>' + ''.join(f'<td>{v}</td>' for v in row) + '</tr>' for row in rows)
    [result] = wuxi(body, 'https://example.org/doc/2026/11/30/test.shtml')
    assert result[-1] == ['5'] * 10
