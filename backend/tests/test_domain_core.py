import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.business.hull import convex_hull, inside_convex_hull
from src.business.allocation import optimize


def test_hull_square_and_boundary():
    pts = [(0, 0), (1, 0), (1, 1), (0, 1), (0.5, 0.5)]
    hull = convex_hull(pts)
    assert len(hull) == 4
    assert inside_convex_hull((0.5, 0.5), hull)
    assert inside_convex_hull((0, 0), hull)          # 顶点
    assert inside_convex_hull((0.5, 0), hull)        # 边
    assert not inside_convex_hull((2, 0.5), hull)
    assert not inside_convex_hull((0.5, 1.01), hull)


def test_hull_degenerate():
    assert inside_convex_hull((1, 1), convex_hull([(1, 1)]))
    line = convex_hull([(0, 0), (2, 2)])
    assert inside_convex_hull((1, 1), line)
    assert not inside_convex_hull((1, 1.1), line)


def _frame(sid, options):
    return {"sample_id": sid, "frame": sid, "options": options}


def _opt(grade, eligible=True, reason=None):
    base = {"backing_grade": grade, "eligible": eligible, "reject_reason": reason,
            "fabric_mm": 1.0, "load_g": 100, "surface_limit_kpa": 10,
            "proposed_kpa": 5.0, "trial_force_n": 5.0, "stop_prediction_kpa": 4.0}
    return base


def test_max_frames_then_min_grades_then_min_switches():
    # 4 个框都能用 薄衬/中衬；薄衬库存2、中衬库存2 => 全排，库存逼出两档但同档聚簇
    frames = [_frame(f"F{i}", [_opt("薄衬"), _opt("中衬")]) for i in range(4)]
    plan = optimize(frames, {"薄衬": 2, "中衬": 2})
    assert plan["scheduled"] == 4
    assert plan["grade_usage"] == {"薄衬": 2, "中衬": 2}
    # 最少换档：同档聚簇成两个连续块，仅 1 次换档（块的先后无业务语义）。
    grades = [a["backing_grade"] for a in plan["assignments"]]
    assert plan["switches"] == 1
    assert grades == sorted(grades) or grades == sorted(grades, reverse=True)
    assert len(set(grades)) == 2


def test_inventory_caps_and_unassigned_reason():
    frames = [_frame(f"F{i}", [_opt("薄衬"), _opt("中衬")]) for i in range(5)]
    plan = optimize(frames, {"薄衬": 1, "中衬": 1})
    assert plan["scheduled"] == 2
    assert len(plan["unassigned"]) == 3
    assert "库存不足" in plan["unassigned"][0]["reason"]


def test_ineligible_frame_reason():
    frames = [_frame("F1", [_opt("厚衬", eligible=False, reason="载荷/厚度落在同档试片凸包外")])]
    plan = optimize(frames, {"厚衬": 5})
    assert plan["scheduled"] == 0
    assert "凸包外" in plan["unassigned"][0]["reason"]


def test_locked_claims_hold_and_consume_stock():
    frames = [_frame(f"F{i}", [_opt("薄衬"), _opt("中衬")]) for i in range(3)]
    # F0 已领薄衬；薄衬仅剩1，重排不得移动 F0
    plan = optimize(frames, {"薄衬": 1, "中衬": 3}, locked={"F0": "薄衬"})
    by_id = {a["sample_id"]: a for a in plan["assignments"]}
    assert by_id["F0"]["backing_grade"] == "薄衬" and by_id["F0"]["claimed"] is True
    assert plan["scheduled"] == 3


def test_empty_stock():
    frames = [_frame("F1", [_opt("薄衬")])]
    plan = optimize(frames, {"薄衬": 0})
    assert plan["scheduled"] == 0
    assert plan["unassigned"][0]["reason"].endswith("背衬档库存不足")


def test_prefer_fewer_grades_when_same_frame_count():
    # 3 个框都能用 薄衬/中衬；薄衬库存足够排全部 => 应只启用薄衬一档、零换档
    frames = [_frame(f"F{i}", [_opt("薄衬"), _opt("中衬")]) for i in range(3)]
    plan = optimize(frames, {"薄衬": 5, "中衬": 5})
    assert plan["scheduled"] == 3
    assert set(plan["grade_usage"]) == {"薄衬"}
    assert plan["switches"] == 0


def test_locked_grade_missing_from_stock_is_tolerated():
    # 已领档位不在当前库存字典里时不应报错，且锁定照旧
    frames = [_frame("F0", [_opt("厚衬")]), _frame("F1", [_opt("薄衬")])]
    plan = optimize(frames, {"薄衬": 3}, locked={"F0": "厚衬"})
    by_id = {a["sample_id"]: a for a in plan["assignments"]}
    assert by_id["F0"]["backing_grade"] == "厚衬" and by_id["F0"]["claimed"] is True
    assert by_id["F1"]["backing_grade"] == "薄衬"
