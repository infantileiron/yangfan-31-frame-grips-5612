from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from typing import Annotated

from src.constants.workflow import Decision

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Request):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Import(Request):
    name: Name
    csv: Annotated[str, StringConstraints(min_length=1, max_length=1_000_000)]


class RunRequest(Request):
    dataset_id: Annotated[str, StringConstraints(min_length=36, max_length=36)]
    label: Name
    parameter: FiniteFloat


class ReviewRequest(Request):
    decision: Decision
    samples: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=120)]], Field(max_length=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]


class BackingOptionRequest(Request):
    backing_grade: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
    fabric_mm: FiniteFloat


class FrameRequest(Request):
    sample_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    frame: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    coupon_load_g: FiniteFloat
    surface_limit_kpa: FiniteFloat
    pad_area_cm2: FiniteFloat
    pad_count: FiniteFloat
    backing_options: Annotated[list[BackingOptionRequest], Field(min_length=1, max_length=10)]


class StockItem(Request):
    backing_grade: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
    on_hand: Annotated[int, Field(ge=0, le=1_000_000)]


class PlanRequest(Request):
    label: Name
    reserve_kpa: FiniteFloat = 0.8
    frames: Annotated[list[FrameRequest], Field(min_length=1, max_length=2000)]
    stock: Annotated[list[StockItem], Field(min_length=1, max_length=20)]


class StockAdjustRequest(Request):
    stock: Annotated[list[StockItem], Field(min_length=1, max_length=20)]


class ClaimRequest(Request):
    sample_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    backing_grade: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
    client_token: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8, max_length=80)]
