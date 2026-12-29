from app.api.openapi_responses import api_responses
from app.schemas.validation import field_issue
from app.core.api_errors import FieldValidationError
from pydantic_core import PydanticCustomError
from app.schemas import response_contracts as contracts
from fastapi import Response as OpenAPIResponse

import logging
from uuid import UUID
from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy.orm import Session
from app.api.dependencies.current_user import get_current_user
from app.db.session import get_db
from app.schemas.payment import FeeCreate, PaymentCreate
from app.services.payment_service import PaymentService
from app.services.payment_summary_service import PaymentSummaryService
from app.services.payment_access_service import PaymentAccessService
from app.models.payment import PaymentTransaction

router = APIRouter(tags=["Payments"])

@router.post(
    "/payments/fees",
    status_code=201,
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.FeeCreated,
        success_status=201,
    ),
)
def create_fee(data: FeeCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    fee = PaymentService.create_fee(db, user, data)
    return {"id": fee.id, "agreed_amount": str(fee.agreed_amount)}

@router.post(
    "/payments/transactions",
    status_code=201,
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.PaymentRecorded,
        success_status=201,
    ),
)
def record_payment(data: PaymentCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    tx = PaymentService.record(db, user, data)
    return {"id": tx.id, "amount": str(tx.amount)}

@router.get(
    "/payments/summary",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.PaymentSummary),
)
def organization_summary(db: Session = Depends(get_db), user=Depends(get_current_user)):
    PaymentAccessService.require_admin(user, "payments.reports.view")
    return PaymentSummaryService.summary(db, user)

@router.get(
    "/clients/{client_id}/payments",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.PaymentSummary),
)
def client_summary(client_id: UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return PaymentSummaryService.summary(db, user, client_id=client_id)

@router.get(
    "/cases/{case_id}/payments",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.PaymentSummary),
)
def case_summary(case_id: UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return PaymentSummaryService.summary(db, user, case_id=case_id)

@router.get(
    "/payments/transactions",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.PaymentHistoryItem],
    ),
)
def history(client_id: UUID | None = None, page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100), db: Session = Depends(get_db), user=Depends(get_current_user), case_id: UUID | None = None):
    account_id, _ = PaymentAccessService.require_admin(user, "payments.view")
    q = db.query(PaymentTransaction).filter_by(account_id=account_id)
    if client_id:
        q = q.filter_by(client_id=client_id)
    case_amounts = None
    if case_id is not None:
        case, _ = CaseService.get_visible(db, user, case_id)
        if client_id is not None and client_id != case.client_id:
            raise HTTPException(404, "Case not found.")
        allocations = db.query(PaymentAllocation.transaction_id.label("transaction_id"),
                               func.sum(PaymentAllocation.amount).label("case_amount")).filter(
            PaymentAllocation.account_id == account_id,
            PaymentAllocation.client_id == case.client_id,
            (PaymentAllocation.fee_agreement_id.in_(db.query(FeeAgreement.id).filter_by(account_id=account_id, client_id=case.client_id, case_id=case_id))) |
            (PaymentAllocation.expense_id.in_(db.query(ClientExpense.id).filter_by(account_id=account_id, client_id=case.client_id, case_id=case_id)))
        ).group_by(PaymentAllocation.transaction_id).subquery()
        q = q.filter(PaymentTransaction.client_id == case.client_id).join(
            allocations, allocations.c.transaction_id == PaymentTransaction.id)
        case_amounts = allocations
    total = q.count()
    rows = q.order_by(PaymentTransaction.payment_date.desc(), PaymentTransaction.id.desc()).offset((page-1)*page_size).limit(page_size).all()
    scoped = dict(db.query(case_amounts.c.transaction_id, case_amounts.c.case_amount).filter(
        case_amounts.c.transaction_id.in_([x.id for x in rows])).all()) if case_amounts is not None else {}
    # Admin history already requires organization membership; expose only display names.
    names = dict((row.id, " ".join(filter(None, [row.first_name, row.last_name])))
                 for row in db.query(Client.id, Client.first_name, Client.last_name)
                 .filter(Client.account_id == account_id, Client.id.in_({x.client_id for x in rows})).all()) if rows else {}
    allocated = dict(db.query(PaymentAllocation.transaction_id,func.sum(PaymentAllocation.amount)).filter(PaymentAllocation.account_id==account_id,PaymentAllocation.transaction_id.in_([x.id for x in rows])).group_by(PaymentAllocation.transaction_id).all())
    return {"items": [{"id": x.id, "client_id": x.client_id, "client_name": names.get(x.client_id), "amount": str(scoped[x.id] if case_id is not None else x.amount), "available_credit": str(Decimal("0") if case_id is not None or x.reversed_at else x.amount-allocated.get(x.id,Decimal("0"))), "payment_date": x.payment_date, "payment_method": x.payment_method, "transaction_reference": x.transaction_reference, "reversed_at": x.reversed_at, "reversed_by": x.reversed_by, "reversal_reason": x.reversal_reason} for x in rows], "pagination": {"page": page, "page_size": page_size, "total_records": total, "total_pages": (total+page_size-1)//page_size, "has_next": page*page_size<total, "has_previous": page>1}}

from app.schemas.payment_event import HearingCreate, HearingUpdate
from app.services.payment_event_service import PaymentEventService
from app.models.payment import CaseHearing
from app.services.case_service import CaseService

def hearing_response(row):
    return {"id": row.id, "case_id": row.case_id, "hearing_date": row.hearing_date, "status": row.status, "notes": row.notes}

@router.post(
    "/cases/{case_id}/hearings",
    status_code=201,
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.Hearing,
        success_status=201,
    ),
)
def create_hearing(case_id: UUID, data: HearingCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return hearing_response(PaymentEventService.create_hearing(db, user, case_id, data))

@router.patch(
    "/cases/{case_id}/hearings/{hearing_id}",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503, success=contracts.Hearing),
)
def update_hearing(case_id: UUID, hearing_id: UUID, data: HearingUpdate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return hearing_response(PaymentEventService.update_hearing(db, user, case_id, hearing_id, data))

@router.get(
    "/cases/{case_id}/hearings",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.Hearing],
    ),
)
def list_hearings(case_id: UUID, page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    case, _ = CaseService.get_visible(db, user, case_id)
    q = db.query(CaseHearing).filter_by(account_id=case.account_id, client_id=case.client_id, case_id=case.id)
    total = q.count()
    rows = q.order_by(CaseHearing.hearing_date.desc(), CaseHearing.id.desc()).offset((page-1)*10).limit(10).all()
    return {"items": [hearing_response(x) for x in rows], "pagination": {"page":page,"page_size":10,"total_records":total,"total_pages":(total+9)//10,"has_next":page*10<total,"has_previous":page>1}}

@router.post(
    "/cases/{case_id}/payments/confirm-completion",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503, success=contracts.Confirmed),
)
def confirm_completion(case_id: UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return PaymentEventService.confirm_completion(db, user, case_id)

from app.schemas.payment import ExpenseCreate
from app.models.payment import ClientExpense
from app.services.client_service import ClientService

def expense_response(row):
    return {"id":row.id,"client_id":row.client_id,"case_id":row.case_id,"category":row.category,"description":row.description,"amount":str(row.amount),"expense_date":row.expense_date,"due_date":row.due_date,"is_billable":row.is_billable}

@router.post(
    "/payments/expenses",
    status_code=201,
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.Expense,
        success_status=201,
    ),
)
def create_expense(data: ExpenseCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return expense_response(PaymentService.create_expense(db, user, data))

def expense_list(db, user, page, client_id=None, case_id=None):
    q = PaymentAccessService.scope_query(db.query(ClientExpense), ClientExpense, user, "payments.expenses.view")
    if client_id is not None:
        q = q.filter(ClientExpense.client_id == client_id)
    if case_id is not None:
        q = q.filter(ClientExpense.case_id == case_id)
    total = q.count()
    rows = q.order_by(ClientExpense.expense_date.desc(), ClientExpense.id.desc()).offset((page-1)*10).limit(10).all()
    return {"items":[expense_response(x) for x in rows],"pagination":{"page":page,"page_size":10,"total_records":total,"total_pages":(total+9)//10,"has_next":page*10<total,"has_previous":page>1}}

@router.get(
    "/clients/{client_id}/expenses",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.Expense],
    ),
)
def client_expenses(client_id: UUID, page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    ClientService.get_visible(db, user, client_id)
    return expense_list(db,user,page,client_id=client_id)

@router.get(
    "/cases/{case_id}/expenses",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.Expense],
    ),
)
def case_expenses(case_id: UUID, page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    CaseService.get_visible(db,user,case_id)
    return expense_list(db,user,page,case_id=case_id)

from pydantic import BaseModel, ConfigDict, Field

class ReversePayment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=3, max_length=2000)

@router.post(
    "/payments/transactions/{transaction_id}/reverse",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503, success=contracts.Reversal),
)
def reverse_payment(transaction_id: UUID, data: ReversePayment, db: Session = Depends(get_db), user=Depends(get_current_user)):
    tx = PaymentService.reverse(db, user, transaction_id, data.reason)
    return {"id":tx.id,"reversed_at":tx.reversed_at,"reversed_by":tx.reversed_by,"reversal_reason":tx.reversal_reason}

from app.schemas.payment import CreditAllocate

@router.post(
    "/payments/transactions/{transaction_id}/allocate-credit",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.CreditAllocated,
    ),
)
def allocate_credit(transaction_id: UUID, data: CreditAllocate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return PaymentService.allocate_credit(db, user, transaction_id, data)

from decimal import Decimal
from pydantic import model_validator

class FeeAdjustmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    fee_agreement_id: UUID
    request_key: str = Field(min_length=1, max_length=100)
    amount: Decimal = Field(max_digits=14, decimal_places=2)
    percentage: bool = False
    reason: str = Field(min_length=3, max_length=2000)

    @model_validator(mode="after")
    def nonzero(self):
        if self.amount == 0:
            field_issue(self, "amount", "adjustment_zero", "Adjustment cannot be zero.")
        if self.percentage and self.amount < -100:
            field_issue(self, "amount", "discount_range", "Percentage discount cannot exceed 100%.")
        return self

@router.post(
    "/payments/adjustments",
    status_code=201,
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.FeeAdjusted,
        success_status=201,
    ),
)
def adjust_fee(data: FeeAdjustmentCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    return PaymentService.adjust_fee(db,user,data)

from sqlalchemy import func
from app.models.payment import FeeAgreement, PaymentAllocation, PaymentInstallment
from app.models.payment_adjustment import PaymentAdjustment

@router.get(
    "/payments/adjustments",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.NextPage[contracts.FeeAdjustment],
    ),
)
def adjustment_history(fee_agreement_id: UUID, page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    account_id, _ = PaymentAccessService.require_admin(user)
    fee = db.query(FeeAgreement).filter_by(account_id=account_id,id=fee_agreement_id).one_or_none()
    if fee is None:
        raise HTTPException(404,"Fee not found.")
    q = db.query(PaymentAdjustment).filter_by(account_id=account_id,client_id=fee.client_id,fee_agreement_id=fee.id)
    rows = q.order_by(PaymentAdjustment.created_at.desc(),PaymentAdjustment.id.desc()).offset((page-1)*10).limit(11).all()
    return {"items":[{"id":x.id,"amount":str(x.amount),"percentage_value":str(x.percentage_value) if x.percentage_value is not None else None,"percentage_base":str(x.percentage_base) if x.percentage_base is not None else None,"reason":x.reason,"actor_id":x.actor_id,"created_at":x.created_at} for x in rows[:10]],"pagination":{"page":page,"has_next":len(rows)>10}}

@router.get(
    "/payments/targets",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.ShortPage[contracts.PaymentTarget],
    ),
)
def payment_targets(client_id: UUID, case_id: UUID | None = None, kind: str = Query("fee", pattern="^(fee|expense)$"), page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user), all_fees: bool = False):
    ClientService.get_visible(db, user, client_id)
    if all_fees:
        PaymentAccessService.require_admin(user, "payments.view")
        if kind != "fee":
            raise FieldValidationError(["query", "all_fees"], "fee_filter")
    model = FeeAgreement if kind == "fee" else ClientExpense
    q = PaymentAccessService.scope_query(db.query(model), model, user, "payments.view" if kind == "fee" else "payments.expenses.view").filter(model.client_id == client_id)
    if case_id is not None:
        q = q.filter(model.case_id == case_id)
    if kind == "expense":
        q = q.filter(model.is_billable.is_(True))
    total = q.count()
    active = db.query(PaymentTransaction.id).filter(PaymentTransaction.reversed_at.is_(None), PaymentTransaction.client_id == client_id)
    items = []
    ordered = q.order_by(model.created_at.desc(), model.id.desc())
    rows = ordered.all() if all_fees else ordered.offset((page-1)*10).limit(10).all()
    for row in rows:
        amount = row.agreed_amount if kind == "fee" else row.amount
        if kind == "fee":
            amount += db.query(func.coalesce(func.sum(PaymentAdjustment.amount),0)).filter_by(account_id=row.account_id,client_id=client_id,fee_agreement_id=row.id).scalar()
            if row.payment_schedule == "hearing_additional":
                amount += db.query(func.coalesce(func.sum(PaymentInstallment.amount),0)).filter_by(account_id=row.account_id,client_id=client_id,fee_agreement_id=row.id,trigger_type="hearing_additional").scalar()
        target = PaymentAllocation.fee_agreement_id if kind == "fee" else PaymentAllocation.expense_id
        paid = db.query(func.coalesce(func.sum(PaymentAllocation.amount),0)).filter(PaymentAllocation.account_id == row.account_id, PaymentAllocation.client_id == client_id, target == row.id, PaymentAllocation.transaction_id.in_(active)).scalar()
        items.append({"id":row.id,"case_id":row.case_id,"title":row.title if kind == "fee" else row.category,"schedule":row.payment_schedule if kind == "fee" else None,"amount":str(amount),"paid":str(paid),"outstanding":str(amount-paid)})
    return {"items":items,"pagination":{"page":1 if all_fees else page,"total_pages":int(total > 0) if all_fees else (total+9)//10,"has_next":False if all_fees else page*10<total}}

from datetime import date, datetime, timedelta, timezone
from app.models.client import Client

@router.get(
    "/payments/collections",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.Collections),
)
def monthly_collections(db: Session = Depends(get_db), user=Depends(get_current_user)):
    account_id, _ = PaymentAccessService.require_admin(user, "payments.reports.view")
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    items = []
    for offset in range(11, -1, -1):
        month = today.year * 12 + today.month - 1 - offset
        start = date(month // 12, month % 12 + 1, 1)
        end = date((month+1)//12, (month+1)%12+1, 1)
        amount = db.query(func.coalesce(func.sum(PaymentTransaction.amount),0)).filter(
            PaymentTransaction.account_id == account_id, PaymentTransaction.reversed_at.is_(None),
            PaymentTransaction.payment_date >= start, PaymentTransaction.payment_date < end).scalar()
        items.append({"month":start.strftime("%Y-%m"),"received":str(amount)})
    return {"currency":"INR","items":items}

@router.get(
    "/payments/client-balances",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.ShortPage[contracts.ClientBalance],
    ),
)
def client_balances(page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    account_id, _ = PaymentAccessService.require_admin(user, "payments.reports.view")
    q = db.query(Client).filter(Client.account_id == account_id)
    total = q.count()
    rows = q.order_by(Client.id).offset((page-1)*10).limit(10).all()
    return {"items":[{"client_id":row.id,"name":" ".join(filter(None,[row.first_name,row.last_name])),**PaymentSummaryService.summary(db,user,client_id=row.id)} for row in rows],
            "pagination":{"page":page,"total_pages":(total+9)//10,"has_next":page*10<total}}

@router.get(
    "/payments/expenses",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.Page[contracts.Expense],
    ),
)
def organization_expenses(page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    PaymentAccessService.require_admin(user, "payments.reports.view")
    return expense_list(db,user,page)


def due_report(db, user, page, overdue, days=30, *, all_rows=False):
    account_id, _ = PaymentAccessService.require_admin(user, "payments.reports.view")
    return due_report_for_account(db,account_id,page,overdue,days,all_rows=all_rows)

def due_report_for_account(db, account_id, page, overdue, days=30, *, all_rows=False):
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    active = db.query(PaymentTransaction.id).filter_by(account_id=account_id, reversed_at=None)
    paid = db.query(PaymentAllocation.fee_agreement_id, func.sum(PaymentAllocation.amount)).filter(
        PaymentAllocation.account_id == account_id, PaymentAllocation.transaction_id.in_(active),
        PaymentAllocation.fee_agreement_id.is_not(None)).group_by(PaymentAllocation.fee_agreement_id).all()
    remaining_paid = dict(paid)
    rows = []
    def include(d):
        return d < today if overdue else today <= d <= today + timedelta(days=days)
    # Apply fee allocations to dated installments in earliest-due order.
    installments = db.query(PaymentInstallment, FeeAgreement).join(
        FeeAgreement, (FeeAgreement.id == PaymentInstallment.fee_agreement_id) &
        (FeeAgreement.account_id == PaymentInstallment.account_id) &
        (FeeAgreement.client_id == PaymentInstallment.client_id)).filter(
        PaymentInstallment.account_id == account_id, PaymentInstallment.due_date.is_not(None)
    ).order_by(PaymentInstallment.due_date, PaymentInstallment.id)
    for inst, fee in installments.yield_per(500):
        available = remaining_paid.get(fee.id, Decimal("0"))
        applied = min(available, inst.amount)
        remaining_paid[fee.id] = available - applied
        if inst.amount > applied and include(inst.due_date):
            rows.append(dict(id=inst.id, client_id=inst.client_id, case_id=fee.case_id,
                title=fee.title, kind="installment", due_date=inst.due_date,
                amount=str(inst.amount), paid=str(applied), outstanding=str(inst.amount-applied)))
    expense_paid = dict(db.query(PaymentAllocation.expense_id, func.sum(PaymentAllocation.amount)).filter(
        PaymentAllocation.account_id == account_id, PaymentAllocation.transaction_id.in_(active),
        PaymentAllocation.expense_id.is_not(None)).group_by(PaymentAllocation.expense_id).all())
    expenses = db.query(ClientExpense).filter_by(account_id=account_id, is_billable=True).filter(ClientExpense.due_date.is_not(None))
    for expense in expenses.yield_per(500):
        applied = expense_paid.get(expense.id, Decimal("0"))
        if expense.amount > applied and include(expense.due_date):
            rows.append(dict(id=expense.id, client_id=expense.client_id, case_id=expense.case_id,
                title=expense.category, kind="expense", due_date=expense.due_date,
                amount=str(expense.amount), paid=str(applied), outstanding=str(expense.amount-applied)))
    rows.sort(key=lambda row: (row["due_date"], str(row["id"])))
    if all_rows:
        return rows
    total = len(rows)
    return {"as_of":today,"currency":"INR","total_outstanding":str(sum((Decimal(row["outstanding"]) for row in rows), Decimal("0"))),
            "items":rows[(page-1)*10:page*10],"pagination":{"page":page,"page_size":10,"total_records":total,"total_pages":(total+9)//10,"has_next":page*10<total,"has_previous":page>1}}

@router.get(
    "/payments/upcoming",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.DueReport),
)
def upcoming_payments(page: int = Query(1, ge=1), days: int = Query(30, ge=0, le=365), db: Session = Depends(get_db), user=Depends(get_current_user)):
    return due_report(db,user,page,False,days)

@router.get(
    "/payments/overdue",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.DueReport),
)
def overdue_payments(page: int = Query(1, ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    return due_report(db,user,page,True)

from app.services.payment_receipt_service import PaymentReceiptService

@router.post(
    "/payments/transactions/{transaction_id}/receipt",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.ReceiptIssued,
    ),
)
def issue_receipt(transaction_id: UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    row = PaymentReceiptService.issue(db,user,transaction_id)
    return {"id":row.id,"receipt_number":row.receipt_number,"issued_at":row.created_at}

@router.get(
    "/payments/receipts/{receipt_id}",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.Receipt),
)
def get_receipt(receipt_id: UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    row = PaymentReceiptService.get(db,user,receipt_id)
    tx = db.query(PaymentTransaction).filter_by(account_id=row.account_id,client_id=row.client_id,id=row.transaction_id).one()
    return {"id":row.id,"receipt_number":row.receipt_number,"snapshot":row.snapshot,"reversed_at":tx.reversed_at}

from fastapi.responses import Response
from app.services.payment_receipt_pdf import render_receipt

@router.get(
    "/payments/receipts/{receipt_id}/download",
    response_class=OpenAPIResponse,
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, binary=('application/pdf',)),
)
def download_receipt(receipt_id: UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    row = PaymentReceiptService.get(db,user,receipt_id)
    tx = db.query(PaymentTransaction).filter_by(account_id=row.account_id,client_id=row.client_id,id=row.transaction_id).one()
    return Response(content=render_receipt(row,tx.reversed_at),media_type="application/pdf",
        headers={"Content-Disposition":f'attachment; filename="{row.receipt_number}.pdf"', "Cache-Control":"private, no-store"})


from pydantic import BaseModel, ConfigDict, EmailStr
from typing import Literal
from app.models.receipt_email import ReceiptEmailAttempt
from app.services.email_delivery_router import send_receipt_email, receipt_email_ready
from app.core.config import settings

class ReceiptSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient: EmailStr
    request_key: UUID
    confirm_resend: bool = False


class ReceiptEmailAttemptResponse(BaseModel):
    id: UUID
    recipient: EmailStr
    status: Literal["pending", "accepted", "uncertain"]
    created_at: datetime


class EmailHistoryPagination(BaseModel):
    page: int
    total_pages: int
    has_next: bool


class ReceiptEmailHistoryResponse(BaseModel):
    recipient: str | None
    enabled: bool
    items: list[ReceiptEmailAttemptResponse]
    pagination: EmailHistoryPagination


def email_attempt_result(row):
    return {"id":row.id,"recipient":row.recipient,"status":row.status,"created_at":row.created_at}

@router.get(
    "/payments/receipts/{receipt_id}/email-history",
    response_model=ReceiptEmailHistoryResponse,
    responses=api_responses(401, 403, 404, 422, 500, 502, 503),
)
def receipt_email_history(receipt_id: UUID, page: int = Query(1,ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    receipt = PaymentReceiptService.get(db,user,receipt_id)
    client = db.query(Client).filter_by(account_id=receipt.account_id,id=receipt.client_id).one()
    q = db.query(ReceiptEmailAttempt).filter_by(account_id=receipt.account_id,receipt_id=receipt.id)
    total = q.count()
    return {"recipient":client.email,"enabled":receipt_email_ready(),
        "items":[email_attempt_result(x) for x in q.order_by(ReceiptEmailAttempt.created_at.desc(),ReceiptEmailAttempt.id.desc()).offset((page-1)*10).limit(10).all()],
        "pagination":{"page":page,"total_pages":(total+9)//10,"has_next":page*10<total}}

@router.post(
    "/payments/receipts/{receipt_id}/send",
    response_model=ReceiptEmailAttemptResponse,
    summary="Submit a payment receipt email",
    description="Acceptance means the configured transport accepted the PDF receipt for delivery.",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def send_receipt(receipt_id: UUID, data: ReceiptSendRequest, db: Session = Depends(get_db), user=Depends(get_current_user)):
    account_id,actor = PaymentAccessService.require_admin(user,"payments.receipts.send")
    receipt = PaymentReceiptService.get(db,user,receipt_id)
    client = db.query(Client).filter_by(account_id=account_id,id=receipt.client_id).populate_existing().with_for_update().one()
    existing = db.query(ReceiptEmailAttempt).filter_by(account_id=account_id,request_key=data.request_key).one_or_none()
    if existing:
        if existing.receipt_id != receipt.id or existing.recipient != str(data.recipient):
            raise HTTPException(409,"Request key already used.")
        return email_attempt_result(existing)
    if not receipt_email_ready():
        raise HTTPException(503,"Payment email is disabled or not configured.")
    if not client.email or client.email.strip() != str(data.recipient):
        raise HTTPException(409,"Confirm the current registered client email address.")
    tx = db.query(PaymentTransaction).filter_by(account_id=account_id,client_id=client.id,id=receipt.transaction_id).one()
    if tx.reversed_at:
        raise HTTPException(409,"Cannot email a reversed payment receipt.")
    previous = db.query(ReceiptEmailAttempt).filter_by(account_id=account_id,receipt_id=receipt.id).order_by(ReceiptEmailAttempt.created_at.desc()).first()
    if previous and previous.status == "pending":
        raise HTTPException(409,"A delivery is pending; administrator review required.")
    if previous and not data.confirm_resend:
        raise HTTPException(409,"Confirm resend; previous delivery may have succeeded.")
    pdf = render_receipt(receipt)
    receipt_number = receipt.receipt_number
    row = ReceiptEmailAttempt(account_id=account_id,receipt_id=receipt.id,actor_id=actor,request_key=data.request_key,recipient=str(data.recipient),status="pending")
    db.add(row)
    db.flush()
    attempt_id = row.id
    db.commit()
    try:
        send_receipt_email(str(data.recipient), receipt_number, pdf, attempt_id=attempt_id)
        row.status = "accepted"
    except Exception:
        row.status = "uncertain"
    db.commit()
    db.refresh(row)
    return email_attempt_result(row)


from app.models.payment_notification import PaymentNotification
from sqlalchemy.dialects.postgresql import insert as pg_insert
from uuid import uuid4

def notification_scope(db,user):
    account_id, actor = PaymentAccessService.require_admin(user,"payments.reports.view")
    return account_id, actor, db.query(PaymentNotification).filter_by(account_id=account_id,user_id=actor)

@router.post(
    "/payments/notifications/refresh",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.NotificationRefresh,
    ),
)
def refresh_notifications(db: Session = Depends(get_db), user=Depends(get_current_user)):
    account_id, actor, q = notification_scope(db,user)
    count = generate_notifications(db,account_id,actor)
    db.commit()
    return {"created":count,"unread":q.filter(PaymentNotification.read_at.is_(None)).count()}

def generate_notifications(db,account_id,actor):
    today = datetime.now(timezone(timedelta(hours=5,minutes=30))).date()
    prefs = reminder_preferences(db,account_id)
    if not prefs["dashboard_enabled"]:
        return 0
    offsets = prefs["day_offsets"]
    rows = due_report_for_account(db,account_id,1,False,max([0]+[-n for n in offsets if n<0]),all_rows=True) + due_report_for_account(db,account_id,1,True,all_rows=True)
    rows = [row for row in rows if (today-row["due_date"]).days in offsets]
    count = 0
    for row in rows:
        delta = (row["due_date"]-today).days
        stage = "overdue" if delta < 0 else "today" if delta == 0 else "upcoming"
        key = f'{row["kind"]}:{row["id"]}:{row["due_date"]}:{stage}:{-delta}'
        payload = {**row,"id":str(row["id"]),"client_id":str(row["client_id"]),"case_id":str(row["case_id"]) if row["case_id"] else None,"due_date":row["due_date"].isoformat(),"stage":stage}
        result = db.execute(pg_insert(PaymentNotification).values(id=uuid4(),account_id=account_id,user_id=actor,event_key=key,due_date=row["due_date"],payload=payload,created_at=datetime.now(timezone.utc)).on_conflict_do_nothing(index_elements=["account_id","user_id","event_key"]))
        count += result.rowcount
    return count

@router.get(
    "/payments/notifications",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.PaymentNotices),
)
def list_payment_notifications(page: int = Query(1,ge=1), db: Session = Depends(get_db), user=Depends(get_current_user)):
    _,_,q = notification_scope(db,user)
    total = q.count()
    unread = q.filter(PaymentNotification.read_at.is_(None)).count()
    rows = q.order_by(PaymentNotification.created_at.desc(),PaymentNotification.id.desc()).offset((page-1)*10).limit(10).all()
    return {"items":[{"id":x.id,"payload":x.payload,"created_at":x.created_at,"read_at":x.read_at} for x in rows],"unread":unread,"pagination":{"page":page,"total_pages":(total+9)//10,"has_next":page*10<total}}

@router.patch(
    "/payments/notifications/read-all",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503, success=contracts.Updated),
)
def read_all_payment_notifications(db: Session = Depends(get_db), user=Depends(get_current_user)):
    _,_,q = notification_scope(db,user)
    count = q.filter(PaymentNotification.read_at.is_(None)).update({PaymentNotification.read_at:datetime.now(timezone.utc)},synchronize_session=False)
    db.commit()
    return {"updated":count}

@router.patch(
    "/payments/notifications/{notification_id}/read",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503, success=contracts.ReadNotice),
)
def read_payment_notification(notification_id: UUID, db: Session = Depends(get_db), user=Depends(get_current_user)):
    _,_,q = notification_scope(db,user)
    row = q.filter_by(id=notification_id).one_or_none()
    if row is None:
        raise HTTPException(404,"Notification not found.")
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        db.commit()
    return {"id":notification_id,"read":True}


from pydantic import Field, field_validator
from app.models.payment_reminder_settings import PaymentReminderSettings

class ReminderSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dashboard_enabled: bool = True
    email_enabled: bool = False
    whatsapp_enabled: bool = False
    day_offsets: list[int] = Field(default_factory=lambda: [-7,-3,0,1,7], min_length=1,max_length=30)
    send_time: str = Field(default="10:00",pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")

    @field_validator("day_offsets")
    @classmethod
    def validate_offsets(cls, values):
        if any(n < -365 or n > 365 for n in values) or len(set(values)) != len(values):
            raise PydanticCustomError("reminder_offsets", "Offsets must be unique and between -365 and 365.")
        return sorted(values)

def reminder_preferences(db,account_id):
    row = db.get(PaymentReminderSettings,account_id)
    if row is None:
        return ReminderSettingsRequest().model_dump()
    return {key:getattr(row,key) for key in ReminderSettingsRequest.model_fields}

def reminder_readiness():
    return {"email":reminder_email_ready(),"whatsapp":reminder_whatsapp_ready()}

def reminder_settings_response(db,account_id):
    ready = reminder_readiness()
    return {**reminder_preferences(db,account_id),"timezone":"Asia/Kolkata",
            "provider_ready":ready,"external_delivery_ready":any(ready.values())}

@router.get(
    "/payments/settings",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.ReminderSettings),
)
def get_reminder_settings(db: Session = Depends(get_db),user=Depends(get_current_user)):
    account_id,_ = PaymentAccessService.require_admin(user,"payments.reminders.manage")
    return reminder_settings_response(db,account_id)

@router.put(
    "/payments/settings",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.ReminderSettings,
    ),
)
def update_reminder_settings(data: ReminderSettingsRequest,db: Session = Depends(get_db),user=Depends(get_current_user)):
    account_id,actor = PaymentAccessService.require_admin(user,"payments.reminders.manage")
    values = data.model_dump()
    for channel,ready in reminder_readiness().items():
        if values[channel+"_enabled"] and not ready:
            raise HTTPException(409,f"{channel} reminder provider is not configured or enabled on the server.")
    values.update(updated_by=actor,updated_at=datetime.now(timezone.utc))
    db.execute(pg_insert(PaymentReminderSettings).values(account_id=account_id,**values).on_conflict_do_update(index_elements=["account_id"],set_=values))
    db.commit()
    return reminder_settings_response(db,account_id)


from app.models.reminder_consent import ReminderConsent
from app.services.reminder_consent import registered_recipient, consent_state

class ConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    channel: Literal["email","whatsapp"]
    granted: bool
    recipient: str | None = Field(default=None,max_length=255)
    evidence: str = Field(min_length=1,max_length=1000)

def consent_client(db,user,client_id,lock=False):
    account_id,actor = PaymentAccessService.require_admin(user,"payments.reminders.manage")
    q = db.query(Client).filter_by(account_id=account_id,id=client_id)
    client = (q.populate_existing().with_for_update() if lock else q).one_or_none()
    if client is None:
        raise HTTPException(404,"Client not found.")
    return client,actor

@router.get(
    "/clients/{client_id}/reminder-consent",
    responses=api_responses(401, 403, 404, 422, 500, 502, 503, success=contracts.ConsentChannels),
)
def get_client_consent(client_id: UUID,db: Session=Depends(get_db),user=Depends(get_current_user)):
    client,_ = consent_client(db,user,client_id)
    return {"channels":[consent_state(db,client,c) for c in ("email","whatsapp")]}

@router.put(
    "/clients/{client_id}/reminder-consent",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503, success=contracts.ConsentState),
)
def record_client_consent(client_id: UUID,data: ConsentRequest,db: Session=Depends(get_db),user=Depends(get_current_user)):
    client,actor = consent_client(db,user,client_id,True)
    recipient = registered_recipient(client,data.channel)
    if not data.evidence.strip():
        raise FieldValidationError(["body", "evidence"], "evidence_required")
    if data.granted and (client.is_archived or not recipient or recipient!=data.recipient):
        raise HTTPException(409,"Confirm the current registered contact of an active client.")
    db.add(ReminderConsent(account_id=client.account_id,client_id=client.id,actor_id=actor,channel=data.channel,granted=data.granted,recipient=recipient,evidence=data.evidence.strip(),created_at=datetime.now(timezone.utc)))
    db.flush()
    result = consent_state(db,client,data.channel)
    db.commit()
    return result

@router.get(
    "/clients/{client_id}/reminder-consent/history",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.ShortPage[contracts.ConsentHistory],
    ),
)
def client_consent_history(client_id: UUID,page: int=Query(1,ge=1),db: Session=Depends(get_db),user=Depends(get_current_user)):
    client,_ = consent_client(db,user,client_id)
    q = db.query(ReminderConsent).filter_by(account_id=client.account_id,client_id=client.id)
    total = q.count()
    rows = q.order_by(ReminderConsent.created_at.desc(),ReminderConsent.id.desc()).offset((page-1)*10).limit(10).all()
    return {"items":[{"id":x.id,"channel":x.channel,"granted":x.granted,"recipient":x.recipient,"evidence":x.evidence,"actor_id":x.actor_id,"created_at":x.created_at} for x in rows],"pagination":{"page":page,"total_pages":(total+9)//10,"has_next":page*10<total}}


from app.models.reminder_delivery import ReminderDelivery
from app.services.email_delivery_router import reminder_email_ready, send_payment_reminder
from app.services.payment_reminder_template import build_payment_reminder

from app.services.payment_whatsapp import reminder_whatsapp_ready, send_whatsapp_reminder

class ManualReminderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["installment","expense"]
    obligation_id: UUID
    recipient: EmailStr

class WhatsAppReminderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["installment","expense"]
    obligation_id: UUID
    recipient: str = Field(pattern=r"^\+[1-9][0-9]{7,14}$")

@router.post(
    "/payments/reminders/email/preview",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.ReminderPreview,
    ),
)
def preview_email_reminder(data: ManualReminderRequest, db: Session=Depends(get_db), user=Depends(get_current_user)):
    account_id,_ = PaymentAccessService.require_admin(user,"payments.reminders.manage")
    if not reminder_email_ready() or not reminder_preferences(db,account_id)["email_enabled"]:
        raise HTTPException(409,"Email reminder channel is disabled.")
    rows = due_report(db,user,1,False,365,all_rows=True)+due_report(db,user,1,True,all_rows=True)
    row = next((x for x in rows if x["kind"]==data.kind and x["id"]==data.obligation_id),None)
    if not row:
        raise HTTPException(404,"Outstanding dated obligation not found.")
    client = db.query(Client).filter_by(account_id=account_id,id=row["client_id"]).one_or_none()
    if not client:
        raise HTTPException(404,"Client not found.")
    state = consent_state(db,client,"email")
    if not state["granted"] or state["recipient"]!=str(data.recipient):
        raise HTTPException(409,"Email reminders must be enabled for the current registered email.")
    today = datetime.now(timezone(timedelta(hours=5,minutes=30))).date()
    stage = "overdue" if row["due_date"]<today else "today" if row["due_date"]==today else "upcoming"
    message = build_payment_reminder(row["due_date"],row["outstanding"],stage,user.account.name)
    key = f'email:{data.kind}:{data.obligation_id}:{row["due_date"]}:{today}'
    existing = db.query(ReminderDelivery).filter_by(account_id=account_id,event_key=key).first()
    return {**message,"recipient":state["recipient"],"existing_status":existing.status if existing else None}

class ReminderEmailAttemptResponse(BaseModel):
    id: UUID
    status: Literal["pending", "accepted", "uncertain", "cancelled"]


@router.post(
    "/payments/reminders/email",
    response_model=ReminderEmailAttemptResponse,
    summary="Submit a payment reminder email",
    description="Acceptance means the configured transport accepted the reminder for delivery.",
    responses=api_responses(401, 403, 404, 409, 422, 500, 502, 503),
)
def manual_email_reminder(data: ManualReminderRequest,db: Session=Depends(get_db),user=Depends(get_current_user)):
    return deliver_manual_reminder(data,db,user,"email")

@router.post(
    "/payments/reminders/whatsapp",
    responses=api_responses(
        401, 403, 404, 409, 422, 500, 502, 503,
        success=contracts.ReminderAttempt,
    ),
)
def manual_whatsapp_reminder(data: WhatsAppReminderRequest,db: Session=Depends(get_db),user=Depends(get_current_user)):
    return deliver_manual_reminder(data,db,user,"whatsapp")

def deliver_manual_reminder(data,db,user,channel):
    account_id,_ = PaymentAccessService.require_admin(user,"payments.reminders.manage")
    ready,send = (reminder_email_ready,send_payment_reminder) if channel=="email" else (reminder_whatsapp_ready,send_whatsapp_reminder)
    if not ready() or not reminder_preferences(db,account_id)[channel+"_enabled"]:
        raise HTTPException(409,"Reminder channel is disabled.")
    def find_due():
        rows = due_report(db,user,1,False,365,all_rows=True)+due_report(db,user,1,True,all_rows=True)
        return next((x for x in rows if x["kind"]==data.kind and x["id"]==data.obligation_id),None)
    row = find_due()
    if not row:
        raise HTTPException(404,"Outstanding dated obligation not found.")
    client = db.query(Client).filter_by(account_id=account_id,id=row["client_id"]).populate_existing().with_for_update().one()
    state = consent_state(db,client,channel)
    if not state["granted"] or state["recipient"]!=str(data.recipient):
        raise HTTPException(409,"Reminders must be enabled for the current registered contact.")
    today = datetime.now(timezone(timedelta(hours=5,minutes=30))).date()
    key = f'{channel}:{data.kind}:{data.obligation_id}:{row["due_date"]}:{today}'
    existing = db.query(ReminderDelivery).filter_by(account_id=account_id,event_key=key).first()
    if existing:
        return {"id":existing.id,"status":existing.status}
    attempt = ReminderDelivery(account_id=account_id,client_id=client.id,event_key=key,recipient=state["recipient"],status="pending",created_at=datetime.now(timezone.utc))
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    client = db.query(Client).filter_by(account_id=account_id,id=attempt.client_id).populate_existing().with_for_update().one()
    attempt = db.query(ReminderDelivery).filter_by(id=attempt.id,account_id=account_id).with_for_update().populate_existing().one()
    if attempt.status != "pending":
        return {"id":attempt.id,"status":attempt.status}
    db.expire_all()
    row = find_due()
    state = consent_state(db,client,channel)
    if not row or row["client_id"] != client.id or f'{channel}:{data.kind}:{data.obligation_id}:{row["due_date"]}:{today}' != key or not ready() or not state["granted"] or state["recipient"]!=attempt.recipient or not reminder_preferences(db,account_id)[channel+"_enabled"]:
        attempt.status="cancelled"
    else:
        stage = "overdue" if row["due_date"]<today else "today" if row["due_date"]==today else "upcoming"
        try:
            if channel == "email":
                send(attempt.recipient, row["due_date"], row["outstanding"], stage,
                     organization=user.account.name, attempt_id=attempt.id, send_day=today)
            else:
                send(attempt.recipient,row["due_date"],row["outstanding"],stage)
            attempt.status="accepted"
        except Exception as exc:
            logging.getLogger(__name__).warning("Manual reminder uncertain: attempt=%s channel=%s exception_type=%s", attempt.id, channel, type(exc).__name__)
            attempt.status="uncertain"
    db.commit()
    return {"id":attempt.id,"status":attempt.status}

@router.get(
    "/payments/reminders/history",
    responses=api_responses(
        401, 403, 404, 422, 500, 502, 503,
        success=contracts.ShortPage[contracts.ReminderHistory],
    ),
)
def reminder_delivery_history(page: int=Query(1,ge=1),db: Session=Depends(get_db),user=Depends(get_current_user)):
    account_id,_ = PaymentAccessService.require_admin(user,"payments.reminders.manage")
    q = db.query(ReminderDelivery).filter_by(account_id=account_id)
    total=q.count()
    rows=q.order_by(ReminderDelivery.created_at.desc(),ReminderDelivery.id.desc()).offset((page-1)*10).limit(10).all()
    return {"items":[{"id":x.id,"client_id":x.client_id,"recipient":x.recipient,"channel":x.event_key.split(":",1)[0],"status":x.status,"created_at":x.created_at} for x in rows],"pagination":{"page":page,"has_next":page*10<total,"total_pages":(total+9)//10}}


from app.models.payment import ExpenseCategory

DEFAULT_EXPENSE_CATEGORIES = ("Court fees", "Travel", "Printing and photocopying", "Stamp duty", "Notary fees", "Courier", "Other")


class ExpenseCategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)


def expense_category_names(db, account_id):
    names = {name.casefold(): name for name in DEFAULT_EXPENSE_CATEGORIES}
    for (name,) in db.query(ClientExpense.category).filter_by(account_id=account_id).distinct().all():
        names.setdefault(name.strip().casefold(), name.strip())
    for row in db.query(ExpenseCategory).filter_by(account_id=account_id).all():
        names[row.normalized_name] = row.name
    return sorted(names.values(), key=str.casefold)


@router.get(
    "/payments/expense-categories",
    responses=api_responses(401, 403, 422, 500, 502, 503, success=list[str]),
)
def list_expense_categories(db: Session = Depends(get_db), user=Depends(get_current_user)):
    account_id, _ = PaymentAccessService.require_admin(user, "payments.expenses.manage")
    return expense_category_names(db, account_id)


@router.post(
    "/payments/expense-categories",
    status_code=201,
    responses=api_responses(
        401, 403, 409, 422, 500, 502, 503,
        success=str,
        success_status=201,
    ),
)
def add_expense_category(data: ExpenseCategoryCreate, db: Session = Depends(get_db), user=Depends(get_current_user)):
    account_id, _ = PaymentAccessService.require_admin(user, "payments.expenses.manage")
    name = " ".join(data.name.split())
    if not name:
        raise FieldValidationError(["body", "name"], "category_required")
    normalized = name.casefold()
    existing = next((value for value in expense_category_names(db, account_id)
                     if " ".join(value.split()).casefold() == normalized), None)
    if existing is not None:
        return existing
    stmt = (
        pg_insert(ExpenseCategory)
        .values(account_id=account_id, normalized_name=normalized, name=name)
        .on_conflict_do_nothing(index_elements=["account_id", "normalized_name"])
        .returning(ExpenseCategory.name)
    )
    created_name = db.execute(stmt).scalar_one_or_none()
    if created_name is None:
        # A concurrent request may have created the same category.
        existing = db.query(ExpenseCategory.name).filter_by(
            account_id=account_id, normalized_name=normalized
        ).scalar()
        if existing is None:
            db.rollback()
            raise HTTPException(409, "Category creation conflicted. Please retry.")
        db.commit()
        return existing
    db.commit()
    return created_name
