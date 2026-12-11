import json
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.billing.config import BillingSettings
from app.billing.models import Order, PaymentEvent
from app.billing.signature import verify
from app.logging_setup import log_event
from app.models import Account

logger = logging.getLogger("app.billing")

TEXT_FIELDS = ("event_id", "order_id", "session_id", "currency", "plan", "status")


@dataclass(frozen=True)
class Outcome:
    status_code: int
    result: str
    reason: str | None = None


def create_order(db: Session, config: BillingSettings, account_id: UUID, moment: datetime) -> Order:
    order = Order(
        account_id=account_id,
        plan="pro",
        amount=config.pro_price_minor,
        currency=config.pro_currency,
        period_days=config.pro_period_days,
        provider_session_id=secrets.token_urlsafe(24),
        status="created",
        created_at=moment,
    )
    db.add(order)
    db.flush()
    return order


def checkout_url(config: BillingSettings, order: Order) -> str:
    query = urlencode({
        "session_id": order.provider_session_id,
        "order_id": str(order.id),
        "amount": order.amount,
        "currency": order.currency,
        "plan": order.plan,
        "return_url": f"{config.payment_return_url}?order_id={order.id}",
    })
    return f"{config.payment_provider_url.rstrip('/')}/checkout?{query}"


def parse(body: bytes) -> dict | None:
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    if not all(isinstance(data.get(key), str) and 0 < len(data[key]) <= 64 for key in TEXT_FIELDS):
        return None
    if not isinstance(data.get("amount"), int) or isinstance(data["amount"], bool):
        return None
    return data


def order_uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def mismatch(order: Order | None, data: dict) -> str | None:
    if order is None:
        return "order_unknown"
    if order.status != "created":
        return "order_not_payable"
    if not secrets.compare_digest(order.provider_session_id, data["session_id"]):
        return "session_mismatch"
    if order.amount != data["amount"]:
        return "amount_mismatch"
    if order.currency != data["currency"]:
        return "currency_mismatch"
    if order.plan != data["plan"]:
        return "plan_mismatch"
    if data["status"] != "succeeded":
        return "payment_not_succeeded"
    return None


def reject(db: Session, event_id: str, order_id: UUID | None, reason: str, request_id: str) -> Outcome:
    db.execute(
        update(PaymentEvent).where(PaymentEvent.event_id == event_id).values(result="rejected", reason=reason, order_id=order_id)
    )
    db.commit()
    log_event(logger, "payment.rejected", logging.WARNING, request_id=request_id, event_id=event_id,
              order_id=str(order_id) if order_id else None, reason=reason)
    return Outcome(409, "rejected", reason)


def extend_subscription(db: Session, account_id: UUID, days: int, moment: datetime) -> None:
    account = db.get(Account, account_id, with_for_update=True)
    start = account.pro_until if account.pro_until and account.pro_until > moment else moment
    account.pro_until = start + timedelta(days=days)


def process_notification(
    db: Session, config: BillingSettings, *, body: bytes, timestamp: str | None, signature: str | None,
    moment: datetime, request_id: str,
) -> Outcome:
    secret = config.webhook_secret()
    if secret is None:
        log_event(logger, "payment.not_configured", logging.ERROR, request_id=request_id)
        return Outcome(503, "unavailable")
    failure = verify(secret, timestamp, signature, body, int(moment.timestamp()), config.payment_signature_tolerance_seconds)
    if failure:
        log_event(logger, "payment.unauthenticated", logging.WARNING, request_id=request_id, reason=failure)
        return Outcome(401, "unauthenticated")

    data = parse(body)
    if data is None:
        log_event(logger, "payment.malformed", logging.WARNING, request_id=request_id, reason="payload_invalid")
        return Outcome(400, "malformed")

    event_id = data["event_id"]
    inserted = db.execute(
        insert(PaymentEvent)
        .values(event_id=event_id, order_id=None, result="accepted", reason=None, received_at=moment)
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(PaymentEvent.event_id)
    ).first()
    if inserted is None:
        db.rollback()
        log_event(logger, "payment.duplicate", request_id=request_id, event_id=event_id)
        return Outcome(200, "duplicate")

    order_id = order_uuid(data["order_id"])
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update()) if order_id else None
    reason = mismatch(order, data)
    if reason:
        return reject(db, event_id, order.id if order else None, reason, request_id)

    db.execute(update(Order).where(Order.id == order.id).values(status="paid", paid_at=moment))
    db.execute(update(PaymentEvent).where(PaymentEvent.event_id == event_id).values(order_id=order.id))
    extend_subscription(db, order.account_id, order.period_days, moment)
    db.commit()
    log_event(logger, "payment.accepted", request_id=request_id, event_id=event_id, order_id=str(order.id),
              user_id=str(order.account_id))
    return Outcome(200, "accepted")
