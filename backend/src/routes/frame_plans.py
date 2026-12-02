from fastapi import APIRouter, Depends

from src.routes.dependencies import analyst, current_account
from src.schemas.requests import ClaimRequest, PlanRequest, StockAdjustRequest
from src.services import frame_plans

router = APIRouter(prefix="/frame-plans", dependencies=[Depends(current_account)])


@router.post("", status_code=201, summary="申报样框备选背衬并生成排料方案")
def create_plan(body: PlanRequest, account=Depends(analyst)):
    return frame_plans.create_plan(body, account.email)


@router.get("", summary="列出排料方案")
def list_plans():
    return frame_plans.list_plans()


@router.get("/{plan_id}", summary="读取方案：台架可领搭配与未排上原因")
def get_plan(plan_id: str):
    return frame_plans.get_plan(plan_id)


@router.put("/{plan_id}/stock", summary="库存变动后重排未领样框（已领搭配照旧）")
def adjust_stock(plan_id: str, body: StockAdjustRequest, account=Depends(analyst)):
    return frame_plans.adjust_stock(plan_id, body, account.email)


@router.post("/{plan_id}/claims", status_code=201, summary="按当前方案领取一套料（幂等）")
def claim(plan_id: str, body: ClaimRequest, account=Depends(analyst)):
    return frame_plans.claim_material(plan_id, body, account.email)


@router.get("/{plan_id}/claims", summary="读取领料记录")
def list_claims(plan_id: str):
    return frame_plans.list_claims(plan_id)
