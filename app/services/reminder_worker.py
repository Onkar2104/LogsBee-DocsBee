"""One-shot scheduler. Run via an external cron or dedicated worker service."""
import argparse
import logging
from app.services.reminder_schedule import scheduled_events
from datetime import datetime, timezone, timedelta
from uuid import uuid4
from sqlalchemy.dialects.postgresql import insert
from app.integrations.logsbee.client import logsbee_client
from app.core.config import settings
from app.core.external_email_client import close_external_email_client
from app.db.session import SessionLocal
from app.models.client import Client
from app.models.reminder_delivery import ReminderDelivery
from app.models.payment_reminder_settings import PaymentReminderSettings
from app.services.reminder_consent import consent_state
from app.services.email_delivery_router import reminder_email_ready, send_payment_reminder
from app.services.payment_whatsapp import reminder_whatsapp_ready, send_whatsapp_reminder
from app.api.routes.payments import due_report_for_account, generate_notifications, reminder_preferences

log = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))
CHANNELS = {"email": (reminder_email_ready, send_payment_reminder),
            "whatsapp": (reminder_whatsapp_ready, send_whatsapp_reminder)}

def active_admins(db, account_id=None):
    return [(a, u) for a, u, _ in logsbee_client.get_reminder_admins(account_id)]

def candidates(db, account_id):
    return (due_report_for_account(db,account_id,1,False,365,all_rows=True)
            + due_report_for_account(db,account_id,1,True,all_rows=True))

def eligible_event(db, account_id, row, channel, prefs, state, now):
    # Only today's event or yesterday's missed event. Never backfill older events.
    for day in scheduled_events(row["due_date"], prefs.day_offsets, prefs.send_time, now, state["effective_at"], prefs.updated_at):
        prefix = f'{channel}:{row["kind"]}:{row["id"]}:{row["due_date"]}:'
        keys = [prefix+day.isoformat(),prefix+now.date().isoformat()]
        if db.query(ReminderDelivery.id).filter(ReminderDelivery.account_id==account_id,ReminderDelivery.event_key.in_(keys)).first():
            return None
        return day
    return None

def process(account_id, candidate, channel):
    ready, send = CHANNELS[channel]
    with SessionLocal() as db:
        if not active_admins(db,account_id):
            return
        client = db.query(Client).filter_by(account_id=account_id,id=candidate["client_id"]).populate_existing().with_for_update().one_or_none()
        prefs = db.get(PaymentReminderSettings,account_id)
        now = datetime.now(IST)
        if not client or not prefs or not ready() or not getattr(prefs,channel+"_enabled") or now.strftime("%H:%M") < prefs.send_time:
            return
        row = next((x for x in candidates(db,account_id) if x["kind"]==candidate["kind"] and x["id"]==candidate["id"]),None)
        state = consent_state(db,client,channel)
        if not row or not state["granted"]:
            return
        event_day = eligible_event(db,account_id,row,channel,prefs,state,now)
        if event_day is None:
            return
        # Reserve today's key even for catch-up, sharing manual delivery deduplication.
        key = f'{channel}:{row["kind"]}:{row["id"]}:{row["due_date"]}:{now.date()}'
        attempt_id = uuid4()
        claimed = db.execute(insert(ReminderDelivery).values(id=attempt_id,account_id=account_id,client_id=client.id,event_key=key,recipient=state["recipient"],status="pending",created_at=datetime.now(timezone.utc)).on_conflict_do_nothing(index_elements=["account_id","event_key"])).rowcount
        db.commit()
        if not claimed:
            return
        # Durable claim precedes network I/O. Never automatically retry ambiguous sends.
        client = db.query(Client).filter_by(account_id=account_id,id=candidate["client_id"]).populate_existing().with_for_update().one()
        attempt = db.query(ReminderDelivery).filter_by(id=attempt_id,account_id=account_id).with_for_update().one()
        if attempt.status != "pending":
            return
        db.refresh(prefs)
        state = consent_state(db,client,channel)
        row = next((x for x in candidates(db,account_id) if x["kind"]==candidate["kind"] and x["id"]==candidate["id"]),None)
        current = datetime.now(IST)
        if (not active_admins(db,account_id) or not row or not state["granted"] or state["recipient"]!=attempt.recipient
            or not ready() or not getattr(prefs,channel+"_enabled") or current.date()!=now.date()
            or current.strftime("%H:%M") < prefs.send_time
            or (event_day-row["due_date"]).days not in prefs.day_offsets
            or prefs.updated_at > datetime.fromisoformat(f"{event_day.isoformat()}T{prefs.send_time}").replace(tzinfo=IST)
            or not state["effective_at"] or state["effective_at"] > datetime.fromisoformat(f"{event_day.isoformat()}T{prefs.send_time}").replace(tzinfo=IST)
            or key != f'{channel}:{row["kind"]}:{row["id"]}:{row["due_date"]}:{current.date()}'):
            attempt.status="cancelled"
        else:
            stage = "overdue" if row["due_date"]<current.date() else "today" if row["due_date"]==current.date() else "upcoming"
            try:
                if channel == "email":
                    identities = logsbee_client.get_reminder_admins(account_id)
                    if not identities:
                        attempt.status = "cancelled"
                        db.commit()
                        return
                    organization = identities[0][2]
                    send(attempt.recipient, row["due_date"], row["outstanding"], stage,
                         organization=organization, attempt_id=attempt.id, send_day=now.date())
                else:
                    send(attempt.recipient,row["due_date"],row["outstanding"],stage)
                attempt.status="accepted"
            except Exception as exc:
                log.warning("Scheduled reminder uncertain: attempt=%s channel=%s exception_type=%s", attempt.id, channel, type(exc).__name__)
                attempt.status="uncertain"
        db.commit()

def recover_interrupted():
    # Lock rows without waiting for active network calls. An ambiguous attempt
    # is never requeued; its unique event key remains reserved.
    cutoff = datetime.now(timezone.utc)-timedelta(minutes=30)
    with SessionLocal() as db:
        rows = db.query(ReminderDelivery).filter(ReminderDelivery.status=="pending",ReminderDelivery.created_at<cutoff).order_by(ReminderDelivery.created_at).limit(500).with_for_update(skip_locked=True).all()
        for row in rows:
            row.status="uncertain"
        db.commit()
        log.info("Recovered %d interrupted reminder attempts",len(rows))

def dry_run():
    """Read-only eligibility check; never claim, recover, notify or send."""
    counts = {"email": 0, "whatsapp": 0}
    with SessionLocal() as db:
        accounts = {a for a, _ in active_admins(db)}
        now = datetime.now(IST)
        for account_id in accounts:
            prefs = db.get(PaymentReminderSettings, account_id)
            if not prefs or now.strftime("%H:%M") < prefs.send_time:
                continue
            for row in candidates(db, account_id):
                client = db.query(Client).filter_by(account_id=account_id, id=row["client_id"]).one_or_none()
                if not client:
                    continue
                for channel, (ready, _) in CHANNELS.items():
                    if not ready() or not getattr(prefs, channel+"_enabled"):
                        continue
                    state = consent_state(db, client, channel)
                    if state["granted"] and eligible_event(db, account_id, row, channel, prefs, state, now):
                        counts[channel] += 1
        db.rollback()
    log.info("Dry run: eligible email=%d whatsapp=%d; no messages sent", counts["email"], counts["whatsapp"])


def run_once():
    if not settings.payment_reminder_worker_enabled:
        log.info("Automatic reminder worker disabled; no messages sent")
        return
    recover_interrupted()
    with SessionLocal() as db:
        admins = active_admins(db)
        accounts = sorted({a for a,_ in admins})
    for account_id,actor in admins:
        try:
            with SessionLocal() as db:
                if (account_id,actor) not in active_admins(db,account_id):
                    continue
                prefs = reminder_preferences(db,account_id)
                if datetime.now(IST).strftime("%H:%M") >= prefs["send_time"]:
                    count = generate_notifications(db,account_id,actor)
                    db.commit()
                    log.info("Generated %d dashboard notifications",count)
        except Exception:
            log.error("Dashboard notification generation failed.")
    for account_id in accounts:
        try:
            with SessionLocal() as db:
                rows = candidates(db,account_id)
            for row in rows:
                for channel in CHANNELS:
                    try:
                        process(account_id,row,channel)
                    except Exception:
                        log.error("Reminder job failed; inspect delivery ledger.")
        except Exception:
            log.error("Reminder account scan failed.")

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    log.info("Reminder cycle started")
    parser = argparse.ArgumentParser(description="VoiceDocs payment reminder worker")
    parser.add_argument("--dry-run", action="store_true", help="Read-only eligibility check without sending")
    args = parser.parse_args()
    try:
        if args.dry_run:
            dry_run()
        else:
            run_once()
    except Exception as exc:
        log.error("Reminder cycle aborted: %s", type(exc).__name__)
        raise SystemExit(1) from None
    finally:
        close_external_email_client()
    log.info("Reminder cycle finished")
