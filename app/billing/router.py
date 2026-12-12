from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.access import current_account
from app.billing.config import billing_settings
from app.billing.minutes import balance, period_of
from app.billing.models import Order
from app.billing.payments import checkout_url, create_order, process_notification
from app.db import engine, now, session
from app.models import Account, Plan

router = APIRouter(prefix="/billing", tags=["billing"])
Actor = Annotated[UUID, Depends(current_account)]
Database = Annotated[Session, Depends(session)]


class OrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: Literal["pro"]


def order_view(order: Order) -> dict:
    return {"order_id": order.id, "plan": order.plan, "amount": order.amount,
            "currency": order.currency, "status": order.status}


def owned_order(db: Session, order_id: UUID, actor: UUID) -> Order:
    order = db.scalar(select(Order).where(Order.id == order_id, Order.account_id == actor))
    if order is None:
        raise HTTPException(404, "not_found")
    return order


@router.post("/orders", status_code=201)
def post_order(data: OrderRequest, actor: Actor, db: Database):
    config = billing_settings()
    order = create_order(db, config, actor, now())
    result = {**order_view(order), "payment_url": checkout_url(config, order)}
    db.commit()
    return result


@router.get("/orders/{order_id}")
def get_order(order_id: UUID, actor: Actor, db: Database):
    return order_view(owned_order(db, order_id, actor))


RETURN_PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>TranscribAI — возврат после оплаты</title></head>
<body>
<h1>Возврат от платёжного провайдера</h1>
<p>Тариф меняется только после подтверждённого уведомления провайдера, а не по переходу на эту страницу.</p>
<p>Проверьте состояние заказа и тарифа в приложении после входа: <code>GET /billing/orders/{id}</code>, <code>GET /billing/me</code>.</p>
</body></html>"""

RETURN_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


@router.get("/return", response_class=HTMLResponse)
def payment_return():
    # Браузер приходит сюда редиректом от провайдера без токена (TEAM_PLAN 4.7).
    # Страница публичная, поэтому одинакова для любого запроса: параметры (order_id, status)
    # не читаются и не отражаются, данные заказа не показываются, состояние не меняется (T-14).
    return HTMLResponse(RETURN_PAGE, headers=RETURN_HEADERS)


@router.get("/me")
def my_billing(actor: Actor, db: Database):
    moment = now()
    account = db.get(Account, actor)
    active = account.pro_until is not None and account.pro_until > moment
    plan = db.get(Plan, "pro" if active else "free")
    reserved, spent = balance(db, actor, moment)
    return {
        "plan": plan.code,
        "pro_until": account.pro_until if active else None,
        "period": period_of(moment),
        "limit": plan.monthly_minutes,
        "reserved": reserved,
        "spent": spent,
        "available": max(plan.monthly_minutes - reserved - spent, 0),
    }


@router.post("/webhook")
async def payment_webhook(
    request: Request,
    x_payment_timestamp: Annotated[str | None, Header()] = None,
    x_payment_signature: Annotated[str | None, Header()] = None,
):
    body = await request.body()

    def handle():
        with Session(engine()) as db:
            return process_notification(
                db, billing_settings(), body=body, timestamp=x_payment_timestamp,
                signature=x_payment_signature, moment=now(), request_id=request.state.request_id,
            )

    outcome = await run_in_threadpool(handle)
    content = {"result": outcome.result}
    if outcome.status_code == 409:
        content["reason"] = outcome.reason
    return JSONResponse(status_code=outcome.status_code, content=content)
