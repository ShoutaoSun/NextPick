from scripts.data.align_catalog import size_of, match_titles


def test_pack_units_and_decimal_conversion():
    assert size_of('250mL×12盒/箱') == dict(each='250', unit='ml', count=12, total='3000')
    assert size_of('0.75L*2/组')['total'] == '1500.00'
    assert size_of('卫生纸200抽*6')['unit'] == '抽'
    assert size_of('2kg/瓶')['total'] == '2000'


def test_nested_totals_require_agreement():
    assert size_of('原味105克(7条*15克)/盒')['count'] == 7
    assert size_of('养乐多1L(100毫升*10）')['total'] == '1000'
    assert size_of('400克(30克*10支)') is None
    assert size_of('400克(40毫升*10支)') is None


def test_gifts_and_bundles_are_not_single_packs():
    for spec in ('780毫升+赠170', '300克(2包)', '2kg+1kg', '不详', '0g', '250ml*0'):
        assert size_of(spec) is None


def test_title_hint_is_not_a_size_match():
    title = '王老吉凉茶植物饮料饮品罐装310ml*12'
    row = {'name': '王老吉凉茶植物饮料500ml/瓶'}
    assert match_titles(row, {'a': title}) == ['a']
    assert size_of(row['name']) != size_of(title)
