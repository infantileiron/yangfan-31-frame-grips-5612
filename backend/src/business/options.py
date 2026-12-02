"""样框与背衬档的搭配评估。

每个样框可报若干档备选背衬及该档下的实测厚度；逐档判断：
1. (挂样载荷, 实测厚度) 必须落在同档历史试片凸包内，否则不估算停滑压强；
2. 岭回归估算停滑压强，加预留后向上取 0.1 kPa；
3. 预计压强超过压痕限值即淘汰该搭配。
"""

from __future__ import annotations

from .fitting import PressureModel
from .grades import GRADES
from .hull import convex_hull, inside_convex_hull
from .press_sheet import tenth_up

OUTSIDE_HULL = "载荷/厚度落在同档试片凸包外"
OVER_LIMIT = "预计预压超过压痕限值"
UNKNOWN_GRADE = "背衬档不在固定四级内"


def grade_hulls(training):
    hulls = {}
    for grade in GRADES:
        points = [(row["coupon_load_g"], row["fabric_mm"]) for row in training if row["backing_grade"] == grade]
        hulls[grade] = convex_hull(points)
    return hulls


def evaluate_option(frame, grade, thickness, model, hulls, buffer_kpa):
    """评估单个 (样框, 背衬档) 搭配，返回搭配字典。"""
    base = {
        "sample_id": frame["sample_id"], "frame": frame["frame"], "backing_grade": grade,
        "load_g": frame["coupon_load_g"], "fabric_mm": thickness,
        "surface_limit_kpa": frame["surface_limit_kpa"], "reserve_kpa": buffer_kpa,
        "feasible": False, "eligible": False, "reject_reason": None,
        "in_hull": False, "stop_prediction_kpa": None, "proposed_kpa": None, "trial_force_n": None,
    }
    if grade not in GRADES:
        base["reject_reason"] = UNKNOWN_GRADE
        return base
    probe = {"coupon_load_g": frame["coupon_load_g"], "fabric_mm": thickness, "backing_grade": grade}
    if not inside_convex_hull((probe["coupon_load_g"], probe["fabric_mm"]), hulls[grade]):
        base["reject_reason"] = OUTSIDE_HULL
        return base
    base["in_hull"] = True
    estimate = model.predict(probe)
    proposed = tenth_up(estimate + buffer_kpa)
    base["stop_prediction_kpa"] = round(estimate, 3)
    base["proposed_kpa"] = proposed
    if proposed > frame["surface_limit_kpa"]:
        base["reject_reason"] = OVER_LIMIT
        return base
    area_cm2 = frame["pad_area_cm2"] * int(frame["pad_count"])
    base["trial_force_n"] = round(proposed * area_cm2 * 0.1, 2)
    base["total_pad_area_cm2"] = round(area_cm2, 4)
    base["pad_count"] = int(frame["pad_count"])
    base["feasible"] = True
    base["eligible"] = True
    return base


def evaluate_frame(frame, model, hulls, buffer_kpa):
    """评估一个样框申报的全部备选背衬档。"""
    options = [
        evaluate_option(frame, option["backing_grade"], option["fabric_mm"], model, hulls, buffer_kpa)
        for option in frame["backing_options"]
    ]
    return {"sample_id": frame["sample_id"], "frame": frame["frame"], "options": options}


def evaluate_all(frames, training, buffer_kpa):
    """训练模型并评估全部样框的全部备选搭配。"""
    model = PressureModel(training)
    hulls = grade_hulls(training)
    return [evaluate_frame(frame, model, hulls, buffer_kpa) for frame in frames]
