import os
import sys
from pathlib import Path

# 必须在导入应用模块前设置，settings 在导入时读取环境变量。
os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("JWT_ISSUER", "yangfan-test")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import src.config.settings as settings
from migrations.bootstrap import migrate
from src.business.demo import demo_rows
from src.business.profile import PROFILE
from src.models.dataset import Dataset
from src.models.frame import MaterialClaim, Stock
from src.schemas.requests import ClaimRequest, FrameRequest, PlanRequest, StockAdjustRequest
from src.services import frame_plans
from src.utils.csv_data import digest, render_csv
from src.utils.csv_data import parse_csv


@pytest.fixture()
def db_session(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    migrate(engine)
    TestingSession = sessionmaker(engine, expire_on_commit=False, future=True)
    monkeypatch.setattr(settings, "Session", TestingSession)
    monkeypatch.setattr(frame_plans, "Session", TestingSession)
    # 写入演示数据作为训练试片来源。
    columns = PROFILE["columns"]
    rows = parse_csv(render_csv(demo_rows(), [c["key"] for c in columns]), columns)
    with TestingSession() as db:
        db.add(Dataset(name="demo", checksum=digest(rows), rows=rows, author="test"))
        db.commit()
    return TestingSession


def _frame(sample_id, options, load=100, limit=15.0, area=2.5, count=4):
    return FrameRequest.model_validate({
        "sample_id": sample_id, "frame": sample_id, "coupon_load_g": load,
        "surface_limit_kpa": limit, "pad_area_cm2": area, "pad_count": count,
        "backing_options": options,
    })


def _thin(thickness=1.2):
    return {"backing_grade": "薄衬", "fabric_mm": thickness}


def _mid(thickness=1.5):
    return {"backing_grade": "中衬", "fabric_mm": thickness}


def test_create_plan_schedules_and_reports_reasons(db_session):
    # 一个凸包内可排、一个凸包外必被拒。
    good = _frame("F-GOOD", [_thin()])
    bad = _frame("F-BAD", [{"backing_grade": "薄衬", "fabric_mm": 7.8}], load=480)
    body = PlanRequest.model_validate({
        "label": "班次甲", "reserve_kpa": 0.8,
        "frames": [g.model_dump() for g in (good, bad)],
        "stock": [{"backing_grade": "薄衬", "on_hand": 5}],
    })
    view = frame_plans.create_plan(body, "analyst@demo.local")
    result = view["result"]
    assert result["scheduled"] == 1
    scheduled_ids = {a["sample_id"] for a in result["assignments"]}
    assert scheduled_ids == {"F-GOOD"}
    unassigned = {u["sample_id"]: u["reason"] for u in result["unassigned"]}
    assert "凸包外" in unassigned["F-BAD"]
    # 台架可领搭配带完整加载数据。
    assignment = result["assignments"][0]
    assert assignment["trial_force_n"] is not None and assignment["proposed_kpa"] is not None


def test_claim_is_idempotent_and_deducts_once(db_session):
    body = PlanRequest.model_validate({
        "label": "领料", "frames": [_frame("F1", [_thin()]).model_dump()],
        "stock": [{"backing_grade": "薄衬", "on_hand": 3}],
    })
    plan = frame_plans.create_plan(body, "analyst@demo.local")
    claim_body = ClaimRequest.model_validate(
        {"sample_id": "F1", "backing_grade": "薄衬", "client_token": "token-abc-1234"})
    first = frame_plans.claim_material(plan["id"], claim_body, "bench@demo.local")
    assert first["repeated"] is False
    # 同令牌重试：返回同一记录，不再扣库存。
    second = frame_plans.claim_material(plan["id"], claim_body, "bench@demo.local")
    assert second["repeated"] is True and second["id"] == first["id"]
    with db_session() as db:
        stock = db.scalar(select(Stock).where(Stock.plan_id == plan["id"]))
        assert stock.on_hand == 2  # 3 - 1，重试未再扣
        claims = db.scalars(select(MaterialClaim).where(MaterialClaim.plan_id == plan["id"])).all()
        assert len(claims) == 1


def test_claim_rejects_mismatched_grade(db_session):
    body = PlanRequest.model_validate({
        "label": "搭配校验", "frames": [_frame("F1", [_thin(), _mid()]).model_dump()],
        "stock": [{"backing_grade": "薄衬", "on_hand": 1}, {"backing_grade": "中衬", "on_hand": 1}],
    })
    plan = frame_plans.create_plan(body, "analyst@demo.local")
    chosen = plan["result"]["assignments"][0]["backing_grade"]
    other = "中衬" if chosen == "薄衬" else "薄衬"
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        frame_plans.claim_material(plan["id"], ClaimRequest.model_validate(
            {"sample_id": "F1", "backing_grade": other, "client_token": "tok-other-0001"}),
            "bench@demo.local")
    assert exc.value.status_code == 409


def test_stock_change_replans_only_unclaimed(db_session):
    frames = [_frame(f"F{i}", [_thin(), _mid()]).model_dump() for i in range(4)]
    body = PlanRequest.model_validate({
        "label": "重排", "frames": frames,
        "stock": [{"backing_grade": "薄衬", "on_hand": 2}, {"backing_grade": "中衬", "on_hand": 2}],
    })
    plan = frame_plans.create_plan(body, "analyst@demo.local")
    assert plan["result"]["scheduled"] == 4
    first = plan["result"]["assignments"][0]
    # 领走第一个框，记录其档位；后续库存调整必须仍覆盖该已领量。
    frame_plans.claim_material(plan["id"], ClaimRequest.model_validate(
        {"sample_id": first["sample_id"], "backing_grade": first["backing_grade"],
         "client_token": "tok-lock-0001"}), "bench@demo.local")
    locked_grade = first["backing_grade"]
    # 总库存收紧到只剩 2 套，且已领档位保留 1 套占用，重排未领框。
    stock_after = [
        {"backing_grade": locked_grade, "on_hand": 1},
        {"backing_grade": "中衬" if locked_grade == "薄衬" else "薄衬", "on_hand": 1},
    ]
    adjusted = frame_plans.adjust_stock(plan["id"], StockAdjustRequest.model_validate(
        {"stock": stock_after}), "analyst@demo.local")
    result = adjusted["result"]
    locked = {c["sample_id"]: c["backing_grade"] for c in result["locked_claims"]}
    assert first["sample_id"] in locked and locked[first["sample_id"]] == locked_grade
    # 已领框仍在方案里且标 claimed。
    claimed_row = next(a for a in result["assignments"] if a["sample_id"] == first["sample_id"])
    assert claimed_row["claimed"] is True
    # 已领 1 套 + 剩余库存最多再排 1 套。
    assert result["scheduled"] == 2
    assert len(result["unassigned"]) == 2


def test_cannot_claim_unassigned_frame(db_session):
    from fastapi import HTTPException
    body = PlanRequest.model_validate({
        "label": "无库存", "frames": [_frame("F1", [_thin()]).model_dump()],
        "stock": [{"backing_grade": "薄衬", "on_hand": 0}],
    })
    plan = frame_plans.create_plan(body, "analyst@demo.local")
    assert plan["result"]["scheduled"] == 0
    with pytest.raises(HTTPException) as exc:
        frame_plans.claim_material(plan["id"], ClaimRequest.model_validate(
            {"sample_id": "F1", "backing_grade": "薄衬", "client_token": "tok-none-0001"}),
            "bench@demo.local")
    assert exc.value.status_code == 409
