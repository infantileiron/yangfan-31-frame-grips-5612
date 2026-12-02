"""排料优化器。

在库存硬约束下为样框挑选背衬搭配，字典序目标：
1. 尽量多排样框；
2. 排框数相同时尽量少换衬（使用的背衬档数最少）；
3. 再相同则相邻样框的换档次数最少；
4. 最后按申报次序稳定挑选，保证结果可复现。

混合整数规模很小（变量均为 0/1），交给 SciPy 的 HiGHS 求解；
求解器不可用时退回确定性贪心，并在结果中标记 fallback。
"""

from __future__ import annotations

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

# 字典序权重。库存是硬约束（独立的线性上界），以下只决定软目标，必须满足：
# 多排一个框的收益 > 所有启用档罚分总和 > 所有换档罚分总和 > 次序微调总和。
# 因规模有界（样框/背衬档/换档均为小量），取分层常量即可保证严格字典序。
W_MISSING = 1_000_000
W_GRADE = 10_000
W_SWITCH = 100
W_TIE = 1
INF = float("inf")


def optimize(frames, stock, locked=None):
    """计算排料方案。

    frames: evaluate_all 的输出，每框含若干 options（eligible 表示可排）。
    stock: {背衬档: 可用库存数}。
    locked: {sample_id: backing_grade}，已领样框固定占用，不参与重排。
    """
    locked = dict(locked or {})
    ordered = sorted(frames, key=lambda item: item["sample_id"])
    grades = list(dict.fromkeys(stock))
    # 锁定档位若未出现在当前库存列表，也纳入等级集合，保证容量约束覆盖已领占用。
    for grade in locked.values():
        if grade not in grades:
            grades.append(grade)
    locked_usage = {grade: 0 for grade in grades}
    for sample_id, grade in locked.items():
        locked_usage[grade] = locked_usage.get(grade, 0) + 1

    eligible, frame_grades, variables = {}, {}, {}
    index = 0
    free_frames = [frame for frame in ordered if frame["sample_id"] not in locked]
    for frame in free_frames:
        sample_id = frame["sample_id"]
        unique = {}
        for option in frame["options"]:
            if option["eligible"]:
                unique.setdefault(option["backing_grade"], option)
        picks = list(unique.values())
        eligible[sample_id] = picks
        frame_grades[sample_id] = [option["backing_grade"] for option in picks]
        for grade in frame_grades[sample_id]:
            variables[(sample_id, grade)] = index
            index += 1

    grade_index = {grade: index + offset for offset, grade in enumerate(grades)}
    index += len(grades)
    switch_index = {position: index + position for position in range(max(0, len(free_frames) - 1))}
    index += len(switch_index)
    n_vars = index
    if n_vars == 0:
        return _assemble(ordered, eligible, {}, locked, locked_usage, grades, False)

    matrix_rows, lowers, uppers = [], [], []

    def add(rows, lower, upper):
        if not rows:
            return
        matrix_rows.extend(rows)
        lowers.extend(lower if isinstance(lower, (list, tuple)) else [lower] * len(rows))
        uppers.extend(upper if isinstance(upper, (list, tuple)) else [upper] * len(rows))

    # 每框至多排一个搭配。
    for sample_id, used_grades in frame_grades.items():
        row = np.zeros(n_vars)
        for grade in used_grades:
            row[variables[(sample_id, grade)]] = 1.0
        add([row], -INF, 1)

    # 库存硬约束：该档新排搭配数 <= 剩余库存（不含启用标记，确保无法被软目标绕过）。
    # 启用档标记 g 为 0/1：占用数 - M*g <= 0，即 g=0 时该档不允许占用；
    # g 的目标罚分使其在该档无占用时归 0，从而“使用档数”可被最小化。
    big_m = max(1, len(variables))
    enable_rows = []
    for grade in grades:
        cap_row, enable_row = np.zeros(n_vars), np.zeros(n_vars)
        for sample_id, used_grades in frame_grades.items():
            if grade in used_grades:
                cap_row[variables[(sample_id, grade)]] = 1.0
                enable_row[variables[(sample_id, grade)]] = 1.0
        add([cap_row], -INF, stock.get(grade, 0) - locked_usage.get(grade, 0))
        enable_row[grade_index[grade]] = -big_m
        enable_rows.append(enable_row)
    add(enable_rows, -INF, 0.0)

    # 相邻换档指示 z_p（0/1）：枚举“前框选 g、后框选 g′（g≠g′）”的异档组合，
    # 约束 z_p >= x_head,g + x_tail,g' - 1。两框同时选中某异档组合时右端为 1，
    # 迫使 z_p=1；同档或任一未排时右端 <= 0，不触发。这是 L1 距离的标准线性化。
    switch_rows = []
    for position, var_z in switch_index.items():
        head, tail = free_frames[position], free_frames[position + 1]
        for head_grade in grades:
            head_var = variables.get((head["sample_id"], head_grade))
            if head_var is None:
                continue
            for tail_grade in grades:
                if tail_grade == head_grade:
                    continue
                tail_var = variables.get((tail["sample_id"], tail_grade))
                if tail_var is None:
                    continue
                row = np.zeros(n_vars)
                row[var_z] = -1.0
                row[head_var] = 1.0
                row[tail_var] = 1.0
                switch_rows.append(row)
    add(switch_rows, -INF, 1.0)

    objective = np.zeros(n_vars)
    # 所有搭配变量统一负奖励：最大化排框数是第一目标。
    for var in variables.values():
        objective[var] = -W_MISSING
    # 启用档罚分（少换衬，第二目标）；换档罚分（第三目标）。
    for var in grade_index.values():
        objective[var] = W_GRADE
    for var in switch_index.values():
        objective[var] = W_SWITCH
    # 次序微调：靠前的样框、申报顺序中靠前的背衬档获得更小（更优）的系数，
    # 用于在排框数/衬档数/换档数全部相同时稳定破平；所有微调之和严格小于一次换档罚分。
    max_position = max(1, len(free_frames))
    for (sample_id, grade), var in variables.items():
        position = next(pos for pos, frame in enumerate(free_frames) if frame["sample_id"] == sample_id)
        order = frame_grades[sample_id].index(grade)
        rank = position * (len(grades) + 1) + order + 1
        objective[var] += W_TIE * rank / (max_position * (len(grades) + 1) + 1)

    chosen, fallback = {}, False
    constraints = LinearConstraint(np.array(matrix_rows), np.array(lowers), np.array(uppers))
    try:
        result = milp(c=objective, constraints=constraints,
                      integrality=np.ones(n_vars), bounds=Bounds(0, 1),
                      options={"disp": False, "time_limit": 30})
        ok = result.x is not None and getattr(result, "success", False)
    except Exception:
        ok = False
        result = None
    if not ok:
        chosen, fallback = _greedy(frame_grades, stock, locked_usage, grades), True
    else:
        for (sample_id, grade), var in variables.items():
            if result.x[var] > 0.5:
                chosen[sample_id] = grade

    return _assemble(ordered, eligible, chosen, locked, locked_usage, grades, fallback)


def _greedy(frame_grades, stock, locked_usage, grades):
    remaining = {grade: stock.get(grade, 0) - locked_usage.get(grade, 0) for grade in grades}
    chosen = {}
    for sample_id, used_grades in frame_grades.items():
        for grade in used_grades:
            if remaining.get(grade, 0) > 0:
                chosen[sample_id] = grade
                remaining[grade] -= 1
                break
    return chosen


def _assemble(ordered, eligible, chosen, locked, locked_usage, grades, fallback):
    option_lookup = {sample_id: {o["backing_grade"]: o for o in options} for sample_id, options in eligible.items()}
    assignments, unassigned, grade_usage, switches = [], [], {}, 0
    previous_grade = None
    for frame in ordered:
        sample_id = frame["sample_id"]
        if sample_id in locked:
            grade = locked[sample_id]
            option = next((o for o in frame["options"] if o["backing_grade"] == grade), None)
            assignments.append(_assignment(sample_id, frame, grade, option, claimed=True))
            current = grade
        elif sample_id in chosen:
            grade = chosen[sample_id]
            assignments.append(_assignment(sample_id, frame, grade, option_lookup[sample_id][grade], claimed=False))
            current = grade
        else:
            unassigned.append({"sample_id": sample_id, "frame": frame["frame"], "reason": _reason(frame)})
            current = None
        if current is not None:
            grade_usage[current] = grade_usage.get(current, 0) + 1
            if previous_grade is not None and current != previous_grade:
                switches += 1
            previous_grade = current
    return {
        "assignments": assignments, "scheduled": len(assignments), "unassigned": unassigned,
        "grade_usage": grade_usage, "switches": switches, "fallback": fallback,
    }


def _assignment(sample_id, frame, grade, option, claimed):
    first = frame["options"][0]
    payload = {
        "sample_id": sample_id, "frame": frame["frame"], "backing_grade": grade, "claimed": claimed,
        "load_g": first["load_g"], "fabric_mm": None, "surface_limit_kpa": first["surface_limit_kpa"],
        "stop_prediction_kpa": None, "proposed_kpa": None, "trial_force_n": None,
    }
    if option is not None:
        payload.update({
            "fabric_mm": option["fabric_mm"], "stop_prediction_kpa": option["stop_prediction_kpa"],
            "proposed_kpa": option["proposed_kpa"], "trial_force_n": option["trial_force_n"],
        })
    return payload


def _reason(frame):
    if not any(option["eligible"] for option in frame["options"]):
        detail = "；".join(f"{option['backing_grade']}：{option['reject_reason']}" for option in frame["options"])
        return f"无可用搭配（{detail}）"
    return "可排搭配的背衬档库存不足"
