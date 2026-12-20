from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, or_, exists

from app.models.client import ClientCase, ClientAssignment, CaseAssignment, CaseOutcomeHistory
from app.services.case_service import CaseService
from app.services.client_service import ClientService


def update_outcome(db, user, case_id, data):
    CaseService.get_visible(db, user, case_id, "cases.view")
    case, client = CaseService.get_visible(db, user, case_id, "cases.update", lock=True)
    CaseService.require_active(client)
    if case.is_archived:
        raise HTTPException(409, "Restore the case before editing its outcome.")
    _, actor, _ = ClientService.require_permission(user, "cases.update")
    changes = data.model_dump()
    if any(getattr(case, key) != value for key, value in changes.items()):
        previous = {key: getattr(case, key) for key in changes}
        if previous["outcome_date"] is not None:
            previous["outcome_date"] = previous["outcome_date"].isoformat()
        db.add(CaseOutcomeHistory(account_id=case.account_id, client_id=case.client_id,
                                  case_id=case.id, actor_id=actor, previous=previous,
                                  current=data.model_dump(mode="json")))
        for key, value in changes.items():
            setattr(case, key, value)
        case.outcome_updated_by = actor
        case.outcome_updated_at = datetime.now(timezone.utc)
        case.updated_by = actor
    ClientService.commit(db)
    db.refresh(case)
    return case


def performance(db, user):
    account, actor, admin = ClientService.require_permission(user, "cases.view")
    query = db.query(ClientCase.outcome, func.count(ClientCase.id)).filter(
        ClientCase.account_id == account
    )
    if not admin:
        query = query.filter(or_(
            exists().where(ClientAssignment.account_id == ClientCase.account_id,
                           ClientAssignment.client_id == ClientCase.client_id,
                           ClientAssignment.user_id == actor),
            exists().where(CaseAssignment.account_id == ClientCase.account_id,
                           CaseAssignment.case_id == ClientCase.id,
                           CaseAssignment.user_id == actor),
        ))
    counts = dict(query.group_by(ClientCase.outcome).all())
    won, lost = counts.get("won", 0), counts.get("lost", 0)
    total = sum(counts.values())
    return {"total": total, "won": won, "lost": lost, "other": total - won - lost,
            "success_rate": round(100 * won / (won + lost), 1) if won + lost else 0.0}
