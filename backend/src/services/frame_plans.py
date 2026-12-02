"""样框排料与台架领料服务。

规则落地：
- 样框申报若干备选背衬档及各档实测厚度，每框领一套料；
- 仅当 (载荷, 实测厚度) 落在同档试片凸包内才估算停滑压强；
- 加预留后超过压痕限值的搭配直接淘汰；
- 在库存硬约束下尽量多排样框，同样多排时少换衬；
- 排料与领料并发时，只能领取当前方案中存在的搭配；
- 库存变动后只重排未领样框，已领搭配照旧并持续占用库存；
- 领料以 client_token 幂等，重试不重复扣库存。
"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.business.allocation import optimize
from src.business.grades import GRADES
from src.business.options import evaluate_all
from src.config.settings import Session
from src.models.frame import FramePlan, MaterialClaim, Stock
from src.services.audit import record

RESERVE_MIN, RESERVE_MAX = 0.1, 3.0


def _training_rows(db):
    """取最近一份数据版本中的历史试片（训练 split）作为凸包与回归依据。"""
    from src.models.dataset import Dataset
    dataset = db.scalar(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc()))
    if dataset is None:
        raise HTTPException(409, "尚未导入试片数据，无法构建凸包与停滑模型。")
    training = [row for row in dataset.rows if row["split"] == "训练"]
    if len(training) < 32:
        raise HTTPException(409, "训练试片不足，无法稳定构建凸包与停滑模型。")
    return training


def _stock_map(stock_rows):
    return {row.backing_grade: row.on_hand for row in stock_rows}


def _recompute(db, plan, training):
    """依据当前库存与已领锁定，重算未领样框的排料方案。"""
    stock_rows = db.scalars(select(Stock).where(Stock.plan_id == plan.id).with_for_update()).all()
    stock = _stock_map(stock_rows)
    claims = db.scalars(select(MaterialClaim).where(MaterialClaim.plan_id == plan.id)).all()
    locked = {claim.sample_id: claim.backing_grade for claim in claims}
    evaluated = evaluate_all(plan.requests_snapshot, training, plan.reserve_kpa)
    plan.result = optimize(evaluated, stock, locked)
    plan.result["stock"] = stock
    plan.result["locked_claims"] = [
        {"sample_id": claim.sample_id, "backing_grade": claim.backing_grade, "fabric_mm": claim.fabric_mm}
        for claim in claims
    ]
    plan.version += 1
    return plan


def create_plan(body, actor):
    if not RESERVE_MIN <= body.reserve_kpa <= RESERVE_MAX:
        raise HTTPException(422, f"预留压强须在 {RESERVE_MIN}–{RESERVE_MAX} kPa 之间。")
    frames = [frame.model_dump() for frame in body.frames]
    sample_ids = [frame["sample_id"] for frame in frames]
    if len(set(sample_ids)) != len(sample_ids):
        raise HTTPException(422, "样框编号在本次申报中重复。")
    stock_payload = {item.backing_grade: item.on_hand for item in body.stock}
    unknown = [grade for grade in stock_payload if grade not in GRADES]
    if unknown:
        raise HTTPException(422, f"未知背衬档：{'、'.join(unknown)}。")
    for frame in frames:
        grades = [option["backing_grade"] for option in frame["backing_options"]]
        if len(set(grades)) != len(grades):
            raise HTTPException(422, f"{frame['sample_id']} 的备选背衬档重复。")
        bad = [grade for grade in grades if grade not in GRADES]
        if bad:
            raise HTTPException(422, f"{frame['sample_id']} 含未知背衬档：{'、'.join(bad)}。")
    with Session.begin() as db:
        training = _training_rows(db)
        plan = FramePlan(label=body.label, reserve_kpa=body.reserve_kpa,
                         requests_snapshot=frames, result={}, actor=actor)
        db.add(plan)
        db.flush()
        for grade, on_hand in stock_payload.items():
            db.add(Stock(plan_id=plan.id, backing_grade=grade, on_hand=on_hand))
        db.flush()
        _recompute(db, plan, training)
        record(db, actor, "frame_plan_created", plan.id)
        return _view(plan)


def list_plans():
    with Session() as db:
        plans = db.scalars(select(FramePlan).order_by(FramePlan.created_at.desc(), FramePlan.id.desc())).all()
        return [_view(plan, brief=True) for plan in plans]


def require_plan(db, plan_id):
    plan = db.get(FramePlan, plan_id)
    if plan is None:
        raise HTTPException(404, "排料方案不存在。")
    return plan


def get_plan(plan_id):
    with Session() as db:
        return _view(require_plan(db, plan_id))


def adjust_stock(plan_id, body, actor):
    """库存变动后重排未领样框；已领搭配锁定不动。"""
    payload = {item.backing_grade: item.on_hand for item in body.stock}
    unknown = [grade for grade in payload if grade not in GRADES]
    if unknown:
        raise HTTPException(422, f"未知背衬档：{'、'.join(unknown)}。")
    with Session.begin() as db:
        plan = require_plan(db, plan_id)
        training = _training_rows(db)
        stock_rows = db.scalars(select(Stock).where(Stock.plan_id == plan.id).with_for_update()).all()
        existing = {row.backing_grade: row for row in stock_rows}
        claimed_usage = {}
        for claim in db.scalars(select(MaterialClaim).where(MaterialClaim.plan_id == plan.id)).all():
            claimed_usage[claim.backing_grade] = claimed_usage.get(claim.backing_grade, 0) + 1
        for grade, on_hand in payload.items():
            if on_hand < claimed_usage.get(grade, 0):
                raise HTTPException(422, f"{grade} 调整后库存 {on_hand} 少于已领 {claimed_usage[grade]} 套，不能收回已领料。")
            if grade in existing:
                existing[grade].on_hand = on_hand
            else:
                db.add(Stock(plan_id=plan.id, backing_grade=grade, on_hand=on_hand))
        db.flush()
        _recompute(db, plan, training)
        record(db, actor, "frame_stock_adjusted", plan.id)
        return _view(plan)


def claim_material(plan_id, body, actor):
    """领取一套料。行锁串行化同方案并发，client_token 幂等，重试不重复扣库存。"""
    with Session.begin() as db:
        plan = require_plan(db, plan_id)
        # 锁定方案行，串行化同一方案上的并发领料与重排。
        db.execute(select(FramePlan).where(FramePlan.id == plan.id).with_for_update())
        existing = db.scalar(
            select(MaterialClaim).where(
                MaterialClaim.plan_id == plan.id, MaterialClaim.client_token == body.client_token
            ).with_for_update()
        )
        if existing is not None:
            return _claim_view(existing, repeated=True)

        assignment = next((a for a in plan.result.get("assignments", []) if a["sample_id"] == body.sample_id), None)
        if assignment is None:
            raise HTTPException(409, "该样框不在当前可领搭配中（可能未排上或已领）。")
        if assignment["backing_grade"] != body.backing_grade:
            raise HTTPException(409, "申领背衬档与当前方案搭配不符，只能领当前方案里的搭配。")
        if assignment.get("claimed"):
            raise HTTPException(409, "该样框已领取，请勿重复申领。")

        stock_row = db.scalar(
            select(Stock).where(Stock.plan_id == plan.id, Stock.backing_grade == body.backing_grade).with_for_update()
        )
        if stock_row is None or stock_row.on_hand <= 0:
            raise HTTPException(409, f"{body.backing_grade} 库存不足，无法领料。")

        claim = MaterialClaim(
            plan_id=plan.id, sample_id=body.sample_id, backing_grade=body.backing_grade,
            fabric_mm=assignment["fabric_mm"], client_token=body.client_token, claimant=actor,
        )
        db.add(claim)
        stock_row.on_hand -= 1
        try:
            db.flush()
        except IntegrityError as exc:
            raise HTTPException(409, "相同领料令牌已使用，请求按幂等处理。") from exc

        training = _training_rows(db)
        _recompute(db, plan, training)
        record(db, actor, "frame_material_claimed", plan.id)
        return _claim_view(claim, repeated=False)


def list_claims(plan_id):
    with Session() as db:
        require_plan(db, plan_id)
        claims = db.scalars(
            select(MaterialClaim).where(MaterialClaim.plan_id == plan_id)
            .order_by(MaterialClaim.created_at, MaterialClaim.id)
        ).all()
        return [_claim_view(claim) for claim in claims]


def _claim_view(claim, repeated=False):
    return {
        "id": claim.id, "plan_id": claim.plan_id, "sample_id": claim.sample_id,
        "backing_grade": claim.backing_grade, "fabric_mm": claim.fabric_mm,
        "client_token": claim.client_token, "claimant": claim.claimant,
        "repeated": repeated, "created_at": claim.created_at.isoformat(),
    }


def _view(plan, brief=False):
    data = {
        "id": plan.id, "label": plan.label, "reserve_kpa": plan.reserve_kpa,
        "version": plan.version, "actor": plan.actor,
        "created_at": plan.created_at.isoformat(), "updated_at": plan.updated_at.isoformat(),
    }
    if not brief:
        data["result"] = plan.result
    else:
        result = plan.result or {}
        data["scheduled"] = result.get("scheduled", 0)
        data["unassigned_count"] = len(result.get("unassigned", []))
        data["fallback"] = result.get("fallback", False)
    return data
