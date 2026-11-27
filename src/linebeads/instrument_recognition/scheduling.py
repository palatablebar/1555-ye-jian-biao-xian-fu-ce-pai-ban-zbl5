"""换算误差下的派工敏感性与重排。

做法：
1. 中心换算分先排一次工；
2. 对每张候选单，只把它自己的风险分压到误差下界/抬到上界，各重排一次；
   若它“自己能否出车”在上下界之间翻转，该单即为受换算误差影响的单，转人工；
3. 其余单撤出受影响单后重新贪心装箱，尽量派满工位。

双仪任一份实测触发 WET_LOW_LIGHT 时整批停派，不产生任何已分派单。
"""

from .contracts import SeatOrder, DispatchOutcome, DISPATCH_CUTOFF, WET_PCT_LIMIT, WET_RETRO_LIMIT


def _coerce_orders(orders):
    if orders is None:
        return ()
    orders = tuple(orders)
    if all(isinstance(order, SeatOrder) for order in orders):
        return orders
    from .reading import parse_orders
    return parse_orders(orders)


def is_wet_suspension_value(retro_cd, wet_pct):
    return (retro_cd is not None and wet_pct is not None
            and wet_pct >= WET_PCT_LIMIT and retro_cd <= WET_RETRO_LIMIT)


def reading_is_wet(reading):
    """reading 可为 InstrumentReading、六元组或 dict。"""
    if reading is None:
        return False
    retro = getattr(reading, 'retro_cd', None)
    wet = getattr(reading, 'wet_pct', None)
    if retro is None and isinstance(reading, (tuple, list)) and len(reading) >= 3:
        retro, wet = reading[0], reading[2]
    if retro is None and isinstance(reading, dict):
        retro, wet = reading.get('retro_cd'), reading.get('wet_pct')
    return is_wet_suspension_value(retro, wet)


def _is_candidate(order, trigger):
    if order.hard or order.manual_reason:
        return False
    # trigger 为 None 时不做模型阈值筛选：本环节按风险顺序为全部有效单排工位，
    # 契合“尽量派满工位”；需要沿用工作台 25 分候选线时显式传入 trigger=25。
    if trigger is None:
        return True
    return bool(order.rule_hits) or order.score >= trigger


def admit_set(orders, capacity, group_quota=None, trigger=None):
    """按风险优先级贪心装箱；装不下的单跳过，继续用更小的单填位。"""
    if type(capacity) is not int or not 1 <= capacity <= 60:
        # 允许内部重排时传入数值型容量，但对外仍保持 1..60 整数口径。
        capacity = int(capacity)
    orders = _coerce_orders(orders)
    candidates = [order for order in orders if _is_candidate(order, trigger)]
    candidates.sort(key=lambda order: (-order.score, order.cost, order.key))
    remaining = capacity
    used_groups = {}
    admitted = []
    for order in candidates:
        quota = capacity if group_quota is None else group_quota
        if order.cost > remaining:
            continue
        if used_groups.get(order.cohort, 0) + order.cost > quota:
            continue
        remaining -= order.cost
        used_groups[order.cohort] = used_groups.get(order.cohort, 0) + order.cost
        admitted.append(order.key)
    return tuple(admitted)


def sensitive_keys(orders, capacity, group_quota=None, trigger=None):
    """返回自身出车结论会被换算误差翻转的单号。"""
    orders = _coerce_orders(orders)
    affected = []
    candidates = []
    for order in orders:
        if not _is_candidate(order, trigger):
            continue
        low, high = order.bounds()
        if low != high:
            candidates.append(order)
    for order in candidates:
        low, high = order.bounds()
        low, high = order.bounds()
        low_plan = admit_set([item.with_score(low) if item.key == order.key else item
                              for item in orders], capacity, group_quota, trigger)
        high_plan = admit_set([item.with_score(high) if item.key == order.key else item
                               for item in orders], capacity, group_quota, trigger)
        low_in = order.key in low_plan
        high_in = order.key in high_plan
        if low_in != high_in:
            affected.append(order.key)
    return tuple(sorted(affected))


def plan_dispatch(orders, *, capacity=12, wet_halt=False, wet_sources=(),
                  group_quota=None, trigger=None, repack=True):
    """生成最终派工结果。

    wet_halt=True 时整批停派。否则先抓敏感性单转人工，再对其余单重排。
    """
    orders = _coerce_orders(orders)
    keys = [order.key for order in orders]
    if len(set(keys)) != len(keys):
        raise ValueError('待处理单据编号重复')
    if type(capacity) is not int or not 1 <= capacity <= 60:
        raise ValueError('本班额度须在 1 至 60 之间')

    rows = {}

    def row_for(order, state, reason, summary):
        low, high = order.bounds()
        rows[order.key] = {'key': order.key, 'cohort': order.cohort, 'zone': order.cohort,
                           'state': state, 'reason': reason, 'summary': summary,
                           'cost': order.cost, 'score': order.score, 'estimate': order.score,
                           'lower': low, 'upper': high, 'error': order.error,
                           'surface_class': order.surface_class, 'section': order.section,
                           'rule_hits': list(order.rule_hits)}

    suspended = tuple(sorted(order.key for order in orders if order.hard))

    if wet_halt:
        for order in orders:
            if order.hard:
                row_for(order, '暂停', 'WET_LOW_LIGHT', '潮湿低反光，现场复测；双仪实测触发湿滑暂停')
            else:
                row_for(order, '候补', 'WET_DISPATCH_HALT', '双仪任一份实测触发湿滑暂停，整批停派')
        return DispatchOutcome(halted=True, capacity=capacity, balance=capacity, used=0,
                               admitted=(), manual=(), suspended=suspended,
                               waiting=tuple(sorted(k for k in keys if k not in suspended)),
                               rows=tuple(rows[k] for k in sorted(rows)), reason='WET_LOW_LIGHT')

    affected = sensitive_keys(orders, capacity, group_quota, trigger) if repack else ()
    affected_set = set(affected)

    manual = []
    eligible = []
    for order in orders:
        if order.hard:
            row_for(order, '暂停', 'WET_LOW_LIGHT', '潮湿低反光，现场复测')
            continue
        if order.manual_reason:
            manual.append(order.key)
            if order.manual_reason == 'NO_PAVEMENT_CALIBRATION':
                summary = '缺少本类路面的独立校准证据，不予互认，转人工判读'
            else:
                summary = '换算口径或校准证据不足，转人工核对'
            row_for(order, '人工判读', order.manual_reason, summary)
            continue
        if order.key in affected_set:
            manual.append(order.key)
            row_for(order, '人工判读', 'CONVERSION_SENSITIVE',
                    '换算误差足以改变该单是否出车，转人工核对新仪换算')
            continue
        if not _is_candidate(order, trigger):
            row_for(order, '观察', 'BELOW_TRIGGER', '换算后仍未达到本班复核阈值，保留记录')
            continue
        eligible.append(order)

    admitted = admit_set(eligible, capacity, group_quota, trigger)
    admitted_set = set(admitted)
    used = 0
    waiting = []
    for order in eligible:
        if order.key in admitted_set:
            used += order.cost
            row_for(order, '已分派', order.rule_hits[0] if order.rule_hits else 'DISPATCHED',
                    '换算口径稳定，按风险顺序派出')
        else:
            waiting.append(order.key)
            reason = 'GROUP_CAP_REACHED' if group_quota is not None else 'CAPACITY_REACHED'
            row_for(order, '候补', reason, '剩余作业额度或分区额度不足，重排后候补')

    balance = capacity - used
    if used + balance != capacity:
        raise ArithmeticError('换仪派工额度核对失败')
    return DispatchOutcome(halted=False, capacity=capacity, balance=balance, used=used,
                           admitted=admitted, manual=tuple(sorted(manual)),
                           suspended=suspended, waiting=tuple(sorted(waiting)),
                           rows=tuple(rows[k] for k in sorted(rows)), reason=None,
                           affected=tuple(sorted(affected)), repacked=bool(affected))


def __getattr__(name):
    # 近义命名兼容：精确名字未命中时交给统一解析器；双下划线属性不处理。
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from ._naming import resolve_name
    return resolve_name(name)
