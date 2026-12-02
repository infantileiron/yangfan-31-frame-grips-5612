from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow


class Stock(Base):
    """背衬档库存。每个 (方案, 背衬档) 一行，on_hand 为当前可用套数。"""

    __tablename__ = "frame_stock"
    __table_args__ = (UniqueConstraint("plan_id", "backing_grade", name="uq_stock_plan_grade"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    plan_id: Mapped[str] = mapped_column(ForeignKey("frame_plans.id", ondelete="CASCADE"), index=True)
    backing_grade: Mapped[str] = mapped_column(String(20))
    on_hand: Mapped[int] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class FramePlan(Base):
    """一次排料方案及其输入快照，库存变动后按版本重排未领样框。"""

    __tablename__ = "frame_plans"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    label: Mapped[str] = mapped_column(String(120))
    reserve_kpa: Mapped[float]
    # 申报快照：样框备选背衬档与各档实测厚度。
    requests_snapshot: Mapped[list] = mapped_column(JSON)
    # 最近一次重排的完整结果（assignments/unassigned/usage 等）。
    result: Mapped[dict] = mapped_column(JSON)
    version: Mapped[int] = mapped_column(Integer, default=1)
    actor: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class MaterialClaim(Base):
    """领料记录。client_token 保证重试不重复扣库存。"""

    __tablename__ = "frame_claims"
    __table_args__ = (UniqueConstraint("plan_id", "client_token", name="uq_claim_plan_token"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    plan_id: Mapped[str] = mapped_column(ForeignKey("frame_plans.id", ondelete="CASCADE"), index=True)
    sample_id: Mapped[str] = mapped_column(String(120), index=True)
    backing_grade: Mapped[str] = mapped_column(String(20))
    fabric_mm: Mapped[float]
    client_token: Mapped[str] = mapped_column(String(80))
    claimant: Mapped[str] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
