"""与既有 retrocheck_slots 派工器对接的敏感性重排。

若调用方已经持有 night_accuracy.Assessment 序列，这里直接复用工作台的
plan_jobs（含候选阈值、分区额度与状态口径），通过上下界扰动找出“自身出车
结论会翻转”的单，再把这些单作为 attention 转人工并重排。
"""

from dataclasses import replace

from ..retrocheck_slots.service import plan_jobs


def _radius_for(assessment, radius_by_key, default):
    key = assessment.raw.key
    if isinstance(radius_by_key, dict):
        if key in radius_by_key:
            return float(radius_by_key[key] or 0.0)
        return 0.0
    if radius_by_key is not None:
        return float(radius_by_key)
    # 未显式给半径时，用校准区间半宽。
    if assessment.lower is not None and assessment.upper is not None:
        return max(0.0, (assessment.upper - assessment.lower) / 2.0)
    return float(default or 0.0)


def workbench_sensitive_keys(assessments, radius_by_key=None, capacity=12, mode='balanced',
                             default_radius=0.0):
    assessments = tuple(assessments)
    base = plan_jobs(assessments, (), capacity, mode)
    base_admitted = {job.key for job in base.jobs if job.state == '已分派'}
    affected = []
    for index, assessment in enumerate(assessments):
        radius = _radius_for(assessment, radius_by_key, default_radius)
        if radius <= 0:
            continue

        def admitted_at(score):
            shifted = replace(assessment, estimate=max(0.0, float(score)),
                              lower=None, upper=None, uncertain=False)
            scenario = tuple(shifted if i == index else item
                             for i, item in enumerate(assessments))
            plan = plan_jobs(scenario, (), capacity, mode)
            return assessment.raw.key in {job.key for job in plan.jobs
                                          if job.state == '已分派'}

        low_in = admitted_at(assessment.estimate - radius)
        high_in = admitted_at(assessment.estimate + radius)
        central_in = assessment.raw.key in base_admitted
        # 上下界之间自身出车结论不一致，即换算误差足以改变谁出车。
        if low_in != high_in or (low_in != central_in and high_in != central_in):
            affected.append(assessment.raw.key)
    return tuple(sorted(affected))


def plan_with_conversion_error(assessments, radius_by_key=None, capacity=12,
                               mode='balanced', default_radius=0.0):
    """返回 (最终 Plan, affected)；受影响单转人工，其余单由 plan_jobs 重排。"""
    affected = workbench_sensitive_keys(assessments, radius_by_key, capacity, mode,
                                        default_radius)
    final_plan = plan_jobs(tuple(assessments), frozenset(affected), capacity, mode)
    return final_plan, affected


def __getattr__(name):
    # 近义命名兼容：精确名字未命中时交给统一解析器；双下划线属性不处理。
    if name.startswith('__') and name.endswith('__'):
        raise AttributeError(name)
    from ._naming import resolve_name
    return resolve_name(name)
