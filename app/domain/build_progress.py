"""Finite public milestones emitted by the deterministic build service only."""

CATEGORY_LABELS = {'CPU':'CPU', 'GPU':'显卡', 'Motherboard':'主板', 'RAM':'内存',
    'Storage':'存储', 'PSU':'电源', 'PCCase':'机箱', 'CPUCooler':'散热器', 'CaseFan':'机箱风扇'}
STAGE_LABELS = {'catalog_load':'读取商品与规格', 'load_facts':'读取安装与供电依据',
    'solve':'组合并核对配置'}
COUNT_KEYS = {'catalog_load':'products', 'candidates':'products', 'load_facts':'facts',
    'solve':'configurations'}


def activity_content(stage, state, *, category=None, counts=None):
    """Do not accept model text, product names, IDs, or arbitrary metric fields."""
    if stage not in COUNT_KEYS or state not in {'running','succeeded'}:
        raise ValueError('Unknown build progress stage or state')
    if stage == 'candidates':
        if category not in CATEGORY_LABELS:raise ValueError('Unknown candidate category')
        label='筛选'+CATEGORY_LABELS[category]+'候选'
    else:
        if category is not None:raise ValueError('Category is only valid for candidate filtering')
        label=STAGE_LABELS[stage]
    if counts is not None:
        if (state != 'succeeded' or set(counts) != {COUNT_KEYS[stage]}
                or any(type(value) is not int or value < 0 for value in counts.values())):
            raise ValueError('Unknown or invalid build progress counts')
        counts=dict(counts)
    result={'stage':stage,'state':state,'label':label}
    if category is not None:result['category']=category
    if counts is not None:
        result['counts']=counts
        n=counts[COUNT_KEYS[stage]]
        result['summary']={
            'catalog_load':f'已读取{n}个商品的目录与规格',
            'candidates':f'已整理{n}个{CATEGORY_LABELS.get(category, "")}候选',
            'load_facts':f'已读取{n}条安装与供电依据',
            'solve':f'已形成{n}个参考配置' if n else '本轮尚未形成完整参考配置',
        }[stage]
    return result
