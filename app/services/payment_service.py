from app.core.api_errors import FieldValidationError, CodedHTTPException, ErrorCode
from decimal import Decimal
from uuid import uuid4
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from app.models.client import Client, ClientCase
from app.models.payment import FeeAgreement, PaymentInstallment, PaymentTransaction, PaymentAllocation, ClientExpense
from app.services.payment_access_service import PaymentAccessService

from app.services.payment_schedule_service import PaymentScheduleService

from app.models.payment_adjustment import PaymentAdjustment

ZERO = Decimal("0.00")

class PaymentService:
    @staticmethod
    def lock_client(db, account_id, client_id):
        client = db.query(Client).filter_by(account_id=account_id, id=client_id).populate_existing().with_for_update().one_or_none()
        if client is None:
            raise HTTPException(404, "Client not found.")
        return client

    @classmethod
    def create_fee(cls, db, user, data, *, commit=True):
        account_id, actor = PaymentAccessService.require_admin(user)
        client = cls.lock_client(db, account_id, data.client_id)
        if client.is_archived:
            raise HTTPException(409, "Client is archived.")
        if data.case_id:
            case = db.query(ClientCase).filter_by(account_id=account_id, client_id=client.id, id=data.case_id).one_or_none()
            if case is None:
                raise HTTPException(404, "Case not found.")
            if case.is_archived:
                raise CodedHTTPException(409, "Case is archived.", code=ErrorCode.CASE_ALREADY_ARCHIVED)
        rows = PaymentScheduleService.initial_rows(data)
        fee = FeeAgreement(account_id=account_id, created_by=actor, **data.model_dump(exclude={"custom_installments", "apply_available_credit"}))
        db.add(fee)
        db.flush()
        PaymentScheduleService.add_initial(db, fee, rows)
        if data.apply_available_credit:
            cls.apply_new_charge_credit(db, user, account_id, actor, client.id, fee.agreed_amount, fee_agreement_id=fee.id)
        if commit:
            db.commit()
        else:
            db.flush()
        db.refresh(fee)
        return fee

    @classmethod
    def record(cls, db, user, data, *, commit=True):
        account_id, actor = PaymentAccessService.require_admin(user, "payments.record")
        client = cls.lock_client(db, account_id, data.client_id)
        if client.is_archived:
            raise HTTPException(409,"Restore archived client first.")
        if data.payment_date > datetime.now(ZoneInfo("Asia/Kolkata")).date():
            raise FieldValidationError(["body", "payment_date"], "future_payment")
        existing = db.query(PaymentTransaction).filter_by(account_id=account_id, idempotency_key=data.idempotency_key).one_or_none()
        if existing:
            raise CodedHTTPException(409, "Payment request already recorded.", code=ErrorCode.PAYMENT_ALREADY_RECORDED)
        if data.auto_allocate_case_id is not None:
            if data.allocations:
                raise FieldValidationError(["body", "allocations"], "allocation_mode")
            data = data.model_copy(update={"allocations": cls.case_allocations(db, account_id, client.id, data.auto_allocate_case_id, data.amount)})
        if sum((a.amount for a in data.allocations), ZERO) > data.amount:
            raise FieldValidationError(["body", "allocations"], "allocation_total", code=ErrorCode.INVALID_PAYMENT_AMOUNT)
        if len({(a.fee_agreement_id, a.expense_id) for a in data.allocations}) != len(data.allocations):
            raise FieldValidationError(["body", "allocations"], "allocation_duplicate")
        cls.validate_allocations(db, account_id, data.client_id, data.allocations)
        tx = PaymentTransaction(account_id=account_id, recorded_by=actor, **data.model_dump(exclude={"allocations", "auto_allocate_case_id"}))
        db.add(tx)
        try:
            db.flush()
            for a in data.allocations:
                db.add(PaymentAllocation(account_id=account_id, client_id=data.client_id, transaction_id=tx.id, **a.model_dump()))
            if commit:
                db.commit()
            else:
                db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "Payment conflicts with an existing record.") from exc
        db.refresh(tx)
        return tx

    @staticmethod
    def case_allocations(db, account_id, client_id, case_id, amount):
        """Called under the client lock; fees first, then billable expenses."""
        from app.schemas.payment import AllocationCreate
        case = db.query(ClientCase).filter_by(account_id=account_id, client_id=client_id, id=case_id).one_or_none()
        if case is None:
            raise HTTPException(404, "Case not found.")
        if case.is_archived:
            raise CodedHTTPException(409, "Case is archived.", code=ErrorCode.CASE_ALREADY_ARCHIVED)
        active = db.query(PaymentTransaction.id).filter_by(account_id=account_id, reversed_at=None)
        remaining = amount
        allocations = []
        for model, field in ((FeeAgreement, "fee_agreement_id"), (ClientExpense, "expense_id")):
            targets = db.query(model).filter_by(account_id=account_id, client_id=client_id, case_id=case_id)
            if model is ClientExpense:
                targets = targets.filter_by(is_billable=True)
            for target in targets.order_by(model.id):
                if remaining <= ZERO:
                    return allocations
                limit = target.agreed_amount if model is FeeAgreement else target.amount
                if model is FeeAgreement:
                    limit += db.query(func.coalesce(func.sum(PaymentAdjustment.amount), 0)).filter_by(account_id=account_id, client_id=client_id, fee_agreement_id=target.id).scalar()
                    if target.payment_schedule == "hearing_additional":
                        limit += db.query(func.coalesce(func.sum(PaymentInstallment.amount), 0)).filter_by(account_id=account_id, client_id=client_id, fee_agreement_id=target.id, trigger_type="hearing_additional").scalar()
                paid = db.query(func.coalesce(func.sum(PaymentAllocation.amount), 0)).filter_by(account_id=account_id, client_id=client_id, **{field: target.id}).filter(PaymentAllocation.transaction_id.in_(active)).scalar()
                applied = min(remaining, max(ZERO, limit - paid))
                if applied > ZERO:
                    if len(allocations) >= 100:
                        raise HTTPException(422, "Too many outstanding charges for one payment.")
                    allocations.append(AllocationCreate(amount=applied, **{field: target.id}))
                    remaining -= applied
        return allocations

    @classmethod
    def create_expense(cls, db, user, data):
        account_id, actor = PaymentAccessService.require_admin(user, "payments.expenses.manage")
        client = cls.lock_client(db, account_id, data.client_id)
        if client.is_archived:
            raise HTTPException(409, "Client is archived.")
        if data.case_id is not None:
            case = db.query(ClientCase).filter_by(account_id=account_id, client_id=client.id, id=data.case_id).one_or_none()
            if case is None:
                raise HTTPException(404, "Case not found.")
            if case.is_archived:
                raise CodedHTTPException(409, "Case is archived.", code=ErrorCode.CASE_ALREADY_ARCHIVED)
        if data.expense_date > datetime.now(ZoneInfo("Asia/Kolkata")).date():
            raise FieldValidationError(["body", "expense_date"], "future_expense")
        expense = ClientExpense(account_id=account_id, created_by=actor, **data.model_dump(exclude={"apply_available_credit"}))
        db.add(expense)
        db.flush()
        if data.apply_available_credit and expense.is_billable:
            cls.apply_new_charge_credit(db, user, account_id, actor, client.id, expense.amount, expense_id=expense.id)
        db.commit()
        db.refresh(expense)
        return expense

    @classmethod
    def apply_new_charge_credit(cls, db, user, account_id, actor, client_id, amount, **target):
        # Caller holds the client row lock; charge and allocations commit together.
        PaymentAccessService.require_admin(user, "payments.record")
        from app.models.payment_credit import PaymentCreditEvent
        from app.schemas.payment import AllocationCreate
        if amount <= ZERO:
            return
        transactions = db.query(PaymentTransaction).filter_by(
            account_id=account_id, client_id=client_id, reversed_at=None
        ).order_by(PaymentTransaction.payment_date, PaymentTransaction.id).all()
        for tx in transactions:
            used = db.query(func.coalesce(func.sum(PaymentAllocation.amount), 0)).filter_by(
                account_id=account_id, client_id=client_id, transaction_id=tx.id
            ).scalar()
            applied = min(amount, max(ZERO, tx.amount-used))
            if applied <= ZERO:
                continue
            allocation = AllocationCreate(amount=applied, **target)
            cls.validate_allocations(db, account_id, client_id, [allocation])
            db.add(PaymentAllocation(account_id=account_id, client_id=client_id, transaction_id=tx.id, **allocation.model_dump()))
            db.add(PaymentCreditEvent(account_id=account_id, client_id=client_id, transaction_id=tx.id,
                request_key=str(uuid4()), actor_id=actor, amount=applied,
                details=[{"fee_agreement_id":str(allocation.fee_agreement_id) if allocation.fee_agreement_id else None,
                          "expense_id":str(allocation.expense_id) if allocation.expense_id else None,"amount":str(applied)}]))
            db.flush()
            amount -= applied
            if amount == ZERO:
                break

    @classmethod
    def reverse(cls, db, user, transaction_id, reason):
        account_id, actor = PaymentAccessService.require_admin(user, "payments.reverse")
        tx = db.query(PaymentTransaction).filter_by(account_id=account_id, id=transaction_id).one_or_none()
        if tx is None:
            raise HTTPException(404, "Payment not found.")
        cls.lock_client(db, account_id, tx.client_id)
        db.refresh(tx)
        if tx.reversed_at is not None:
            raise HTTPException(409, "Payment already reversed.")
        tx.reversed_at = datetime.now(timezone.utc)
        tx.reversed_by = actor
        tx.reversal_reason = reason
        db.commit()
        db.refresh(tx)
        return tx

    @staticmethod
    def require_active_target(db, account_id, client_id, target):
        if target.case_id is not None:
            case = db.query(ClientCase).filter_by(account_id=account_id,client_id=client_id,id=target.case_id).populate_existing().one_or_none()
            if case is None or case.is_archived:
                raise HTTPException(409,"Restore archived case before allocating payments.")

    @staticmethod
    def validate_allocations(db, account_id, client_id, allocations):
        if len({(a.fee_agreement_id, a.expense_id) for a in allocations}) != len(allocations):
            raise FieldValidationError(["body", "allocations"], "allocation_duplicate")
        for index, a in enumerate(allocations):
            if a.expense_id is not None:
                expense = db.query(ClientExpense).filter_by(account_id=account_id, client_id=client_id, id=a.expense_id).one_or_none()
                if expense is None:
                    raise HTTPException(404, "Expense not found.")
                PaymentService.require_active_target(db,account_id,client_id,expense)
                if not expense.is_billable:
                    raise FieldValidationError(["body", "allocations", index, "expense_id"], "allocation_billable")
                paid = db.query(func.coalesce(func.sum(PaymentAllocation.amount), 0)).filter(PaymentAllocation.transaction_id.in_(db.query(PaymentTransaction.id).filter(PaymentTransaction.account_id == account_id, PaymentTransaction.reversed_at.is_(None)))).filter_by(account_id=account_id, client_id=client_id, expense_id=expense.id).scalar()
                if paid + a.amount > expense.amount:
                    raise FieldValidationError(["body", "allocations", index, "amount"], "expense_balance", code=ErrorCode.INVALID_PAYMENT_AMOUNT)
                continue
            fee = db.query(FeeAgreement).filter_by(account_id=account_id, client_id=client_id, id=a.fee_agreement_id).one_or_none()
            if fee is None:
                raise HTTPException(404, "Fee agreement not found.")
            PaymentService.require_active_target(db,account_id,client_id,fee)
            paid = db.query(func.coalesce(func.sum(PaymentAllocation.amount), 0)).filter(PaymentAllocation.transaction_id.in_(db.query(PaymentTransaction.id).filter(PaymentTransaction.account_id == account_id, PaymentTransaction.reversed_at.is_(None)))).filter_by(account_id=account_id, client_id=client_id, fee_agreement_id=fee.id).scalar()
            limit = fee.agreed_amount
            if fee.payment_schedule == "hearing_additional":
                limit += db.query(func.coalesce(func.sum(PaymentInstallment.amount), 0)).filter_by(account_id=account_id, client_id=client_id, fee_agreement_id=fee.id, trigger_type="hearing_additional").scalar()
            limit += db.query(func.coalesce(func.sum(PaymentAdjustment.amount), 0)).filter_by(account_id=account_id, client_id=client_id, fee_agreement_id=fee.id).scalar()
            if paid + a.amount > limit:
                raise FieldValidationError(["body", "allocations", index, "amount"], "fee_balance", code=ErrorCode.INVALID_PAYMENT_AMOUNT)

    @classmethod
    def allocate_credit(cls, db, user, transaction_id, data):
        account_id, actor = PaymentAccessService.require_admin(user, "payments.record")
        tx = db.query(PaymentTransaction).filter_by(account_id=account_id, id=transaction_id).one_or_none()
        if tx is None:
            raise HTTPException(404, "Payment not found.")
        client = cls.lock_client(db, account_id, tx.client_id)
        if client.is_archived:
            raise HTTPException(409,"Restore archived client first.")
        db.refresh(tx)
        if tx.reversed_at is not None:
            raise HTTPException(409, "Payment is reversed.")
        from app.models.payment_credit import PaymentCreditEvent
        prior = db.query(PaymentCreditEvent).filter_by(account_id=account_id, request_key=data.request_key).one_or_none()
        if prior is not None:
            raise HTTPException(409, "Credit request already recorded.")
        allocated = db.query(func.coalesce(func.sum(PaymentAllocation.amount), 0)).filter_by(account_id=account_id, client_id=tx.client_id, transaction_id=tx.id).scalar()
        amount = sum((a.amount for a in data.allocations), ZERO)
        if amount > tx.amount - allocated:
            raise FieldValidationError(["body", "allocations"], "credit_balance", code=ErrorCode.INVALID_PAYMENT_AMOUNT)
        cls.validate_allocations(db, account_id, tx.client_id, data.allocations)
        event = PaymentCreditEvent(account_id=account_id, client_id=tx.client_id, transaction_id=tx.id, request_key=data.request_key, actor_id=actor, amount=amount, details=[{"fee_agreement_id":str(a.fee_agreement_id) if a.fee_agreement_id else None,"expense_id":str(a.expense_id) if a.expense_id else None,"amount":str(a.amount)} for a in data.allocations])
        db.add(event)
        for a in data.allocations:
            db.add(PaymentAllocation(account_id=account_id, client_id=tx.client_id, transaction_id=tx.id, **a.model_dump()))
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "Credit request conflicts with an existing record.") from exc
        return {"transaction_id":tx.id,"allocated_amount":str(amount),"remaining_credit":str(tx.amount-allocated-amount)}

    @staticmethod
    def calculate_adjustment(previous_total, amount, percentage=False):
        from decimal import ROUND_HALF_UP
        if not amount.is_finite() or amount == ZERO:
            raise FieldValidationError(["body", "amount"], "adjustment_invalid")
        if percentage:
            if amount < -100:
                raise FieldValidationError(["body", "amount"], "discount_limit")
            amount = (previous_total * amount / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if amount == ZERO:
                raise FieldValidationError(["body", "amount"], "adjustment_rounding")
        return amount

    @classmethod
    def adjust_fee(cls, db, user, data):
        account_id, actor = PaymentAccessService.require_admin(user)
        fee = db.query(FeeAgreement).filter_by(account_id=account_id, id=data.fee_agreement_id).one_or_none()
        if fee is None:
            raise HTTPException(404, "Fee not found.")
        client = cls.lock_client(db, account_id, fee.client_id)
        db.refresh(fee)
        db.refresh(client)
        if client.is_archived:
            raise HTTPException(409, "Restore archived client first.")
        if fee.case_id:
            case = db.query(ClientCase).filter_by(account_id=account_id,client_id=fee.client_id,id=fee.case_id).one()
            if case.is_archived:
                raise HTTPException(409, "Restore archived case first.")
        if fee.payment_schedule not in ("flexible","once","monthly","custom","hearing_fixed","hearing_additional","completion"):
            raise HTTPException(409, "This schedule requires a dedicated amendment workflow.")
        if db.query(PaymentAdjustment).filter_by(account_id=account_id, request_key=data.request_key).first():
            raise HTTPException(409, "Adjustment already recorded.")
        adjusted = db.query(func.coalesce(func.sum(PaymentAdjustment.amount), 0)).filter_by(account_id=account_id, client_id=fee.client_id, fee_agreement_id=fee.id).scalar()
        active = db.query(PaymentTransaction.id).filter_by(account_id=account_id, reversed_at=None)
        paid = db.query(func.coalesce(func.sum(PaymentAllocation.amount), 0)).filter_by(account_id=account_id, client_id=fee.client_id, fee_agreement_id=fee.id).filter(PaymentAllocation.transaction_id.in_(active)).scalar()
        hearing_charges = ZERO
        if fee.payment_schedule == "hearing_additional":
            hearing_charges = db.query(func.coalesce(func.sum(PaymentInstallment.amount),0)).filter_by(account_id=account_id,client_id=fee.client_id,fee_agreement_id=fee.id,trigger_type="hearing_additional").scalar()
        previous_total = fee.agreed_amount + adjusted + hearing_charges
        amount = cls.calculate_adjustment(previous_total, data.amount, getattr(data, "percentage", False))
        new_total = previous_total + amount
        if new_total < paid or new_total > Decimal("999999999999.99"):
            raise FieldValidationError(["body", "amount"], "adjustment_balance")
        previous_total = fee.agreed_amount + adjusted + hearing_charges
        if fee.payment_schedule == "hearing_fixed":
            accrued = db.query(func.coalesce(func.sum(PaymentInstallment.amount),0)).filter_by(account_id=account_id,client_id=fee.client_id,fee_agreement_id=fee.id).scalar()
            if new_total < accrued:
                raise FieldValidationError(["body", "amount"], "cap_below_charges")
        if fee.payment_schedule == "completion":
            if db.query(PaymentInstallment).filter_by(account_id=account_id,client_id=fee.client_id,fee_agreement_id=fee.id,event_key="completion").first():
                raise HTTPException(409,"Confirmed completion charges require a separate correction workflow.")
        if fee.payment_schedule == "hearing_additional":
            base = db.query(PaymentInstallment).filter_by(account_id=account_id,client_id=fee.client_id,fee_agreement_id=fee.id,event_key="base").one_or_none()
            revised_base = new_total-hearing_charges
            if revised_base <= ZERO or revised_base < paid:
                raise FieldValidationError(["body", "amount"], "base_below_allocations")
            if base is None:
                if previous_total-hearing_charges != ZERO:
                    raise HTTPException(409,"Existing base schedule is inconsistent.")
                PaymentScheduleService.add_initial(db,fee,[(revised_base,fee.first_due_date,"base","base")])
            else:
                if base.amount != previous_total-hearing_charges:
                    raise HTTPException(409,"Existing base schedule is inconsistent.")
                base.amount = revised_base
        if fee.payment_schedule == "once":
            installment = db.query(PaymentInstallment).filter_by(account_id=account_id,client_id=fee.client_id,fee_agreement_id=fee.id,event_key="base").one_or_none()
            if new_total == ZERO:
                raise FieldValidationError(["body", "amount"], "waiver_schedule")
            if installment is None:
                if previous_total != ZERO or fee.first_due_date is None:
                    raise HTTPException(409, "Existing schedule is inconsistent.")
                PaymentScheduleService.add_initial(db,fee,[(new_total,fee.first_due_date,"once","base")])
            else:
                if installment.amount != previous_total:
                    raise HTTPException(409, "Existing schedule is inconsistent.")
                installment.amount = new_total
        if fee.payment_schedule in ("monthly","custom"):
            # Preserve all existing dates and all paid portions. Only future,
            # unpaid capacity may be reduced; increases extend the last future row.
            today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
            installments = db.query(PaymentInstallment).filter_by(
                account_id=account_id,client_id=fee.client_id,fee_agreement_id=fee.id
            ).order_by(PaymentInstallment.due_date,PaymentInstallment.id).all()
            if not installments or any(x.due_date is None for x in installments) or sum((x.amount for x in installments),ZERO)!=previous_total:
                raise HTTPException(409,"Existing installment schedule is inconsistent.")
            remaining_paid = paid
            editable = []
            for installment in installments:
                applied = min(remaining_paid,installment.amount)
                remaining_paid -= applied
                if installment.due_date > today and applied == ZERO:
                    editable.append(installment)
            if not editable:
                raise HTTPException(409,"No unpaid future installment is available for amendment.")
            if amount > ZERO:
                editable[-1].amount += amount
            else:
                remaining = -amount
                # Keep every row positive; removing scheduled rows requires a
                # separate cancellation workflow.
                capacity = sum((x.amount-Decimal("0.01") for x in editable),ZERO)
                if remaining > capacity:
                    raise FieldValidationError(["body", "amount"], "adjustment_installments")
                for installment in reversed(editable):
                    reduction = min(remaining,installment.amount-Decimal("0.01"))
                    installment.amount -= reduction
                    remaining -= reduction
                    if remaining == ZERO:
                        break
        row = PaymentAdjustment(account_id=account_id, client_id=fee.client_id, actor_id=actor, percentage_value=data.amount if getattr(data, "percentage", False) else None, percentage_base=previous_total if getattr(data, "percentage", False) else None, **{**data.model_dump(exclude={"percentage"}), "amount": amount})
        db.add(row)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(409, "Adjustment conflicts with an existing record.") from exc
        db.refresh(row)
        return {"id":row.id,"previous_total":str(previous_total),"adjusted_total":str(new_total),"outstanding":str(new_total-paid)}

    @classmethod
    def create_initial(cls, db, user, client_id, case_id, details):
        from app.schemas.payment import FeeCreate, PaymentCreate
        fee = None
        if details.fee is not None:
            try:
                fee = cls.create_fee(db, user, FeeCreate(client_id=client_id, case_id=case_id, **details.fee.model_dump()), commit=False)
            except FieldValidationError as error:
                error.prepend_body("payment_details", "fee")
                raise
        if details.advance:
            amount = min(details.advance.amount, fee.agreed_amount) if fee is not None else ZERO
            allocations = [{"fee_agreement_id":fee.id,"amount":amount}] if amount > ZERO else []
            try:
                cls.record(db, user, PaymentCreate(client_id=client_id, allocations=allocations, **details.advance.model_dump()), commit=False)
            except FieldValidationError as error:
                error.prepend_body("payment_details", "advance")
                raise
