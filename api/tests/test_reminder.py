import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agent import core, reminder
from db.models.reminder import Reminder
from db.models.user import User
from db.session import Base


@pytest.fixture
def test_db(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    monkeypatch.setattr(reminder, "SessionLocal", TestingSessionLocal)

    db = TestingSessionLocal()
    db.add(User(id=1, phone="+919876543210", name="Test User"))
    db.commit()
    db.close()
    yield TestingSessionLocal
    Base.metadata.drop_all(bind=engine)


def _future_iso(days: int = 1, hour: int = 14, minute: int = 45) -> str:
    base = datetime.now(timezone.utc) + timedelta(days=days)
    return base.replace(hour=hour, minute=minute, second=0, microsecond=0, tzinfo=None).isoformat()


def test_create_and_cancel_single_reminder_hides_ids(test_db):
    due = _future_iso(days=1)
    create_res = reminder.create_reminder(message="call dentist", due_at=due, user_id=1)
    assert "Successfully created reminder: 'call dentist'" in create_res
    assert not re.search(r"#\d+", create_res)

    cancel_res = reminder.cancel_reminder(message="dentist", user_id=1)
    assert cancel_res.startswith("Successfully cancelled reminder: 'call dentist'")
    assert not re.search(r"#\d+", cancel_res)

    with test_db() as db:
        row = db.query(Reminder).filter(Reminder.id == 1).first()
        assert row.status == "cancelled"

    repeat_res = reminder.cancel_reminder(message="dentist", user_id=1)
    assert repeat_res == "No reminders found for you to cancel."


def test_cancel_reminder_ambiguity_shows_time_without_ids(test_db):
    due = _future_iso(days=1)
    reminder.create_reminder(message="submit math report", due_at=due, user_id=1)
    reminder.create_reminder(message="submit physics report", due_at=due, user_id=1)

    ambiguous_res = reminder.cancel_reminder(message="submit report", user_id=1)
    assert "Multiple reminders match" in ambiguous_res
    assert "'submit math report' (scheduled for" in ambiguous_res
    assert "'submit physics report' (scheduled for" in ambiguous_res
    assert not re.search(r"#\d+", ambiguous_res)

    resolved_res = reminder.cancel_reminder(message="submit physics report", user_id=1)
    assert resolved_res.startswith("Successfully cancelled reminder: 'submit physics report'")

    with test_db() as db:
        r1 = db.query(Reminder).filter(Reminder.id == 1).first()
        r2 = db.query(Reminder).filter(Reminder.id == 2).first()
        assert r1.status == "pending"
        assert r2.status == "cancelled"


def test_disambiguate_same_task_by_original_due_at(test_db):
    due_early = _future_iso(days=1, hour=14, minute=45)
    due_late = _future_iso(days=1, hour=18, minute=45)
    new_due = _future_iso(days=2, hour=10, minute=0)

    reminder.create_reminder(message="Apply at 10 companies", due_at=due_early, user_id=1)
    reminder.create_reminder(message="Apply at 10 companies", due_at=due_late, user_id=1)

    # Without original_due_at, it surfaces both times without IDs
    ambiguous = reminder.cancel_reminder(message="Apply at 10 companies", user_id=1)
    assert "Multiple reminders match" in ambiguous
    assert "02:45 PM" in ambiguous
    assert "06:45 PM" in ambiguous
    assert not re.search(r"#\d+", ambiguous)

    # Disambiguate update using original_due_at (18:45)
    upd = reminder.update_reminder(
        message="Apply at 10 companies",
        due_at=new_due,
        original_due_at="18:45",
        user_id=1,
    )
    assert upd.startswith("Successfully updated reminder: 'Apply at 10 companies' rescheduled for")
    assert not re.search(r"#\d+", upd)

    # Disambiguate cancel using original_due_at (02:45 PM)
    can = reminder.cancel_reminder(
        message="Apply at 10 companies",
        original_due_at="2:45 PM",
        user_id=1,
    )
    assert can.startswith("Successfully cancelled reminder: 'Apply at 10 companies'")

    with test_db() as db:
        r1 = db.query(Reminder).filter(Reminder.id == 1).first()
        r2 = db.query(Reminder).filter(Reminder.id == 2).first()
        assert r1.status == "cancelled"
        assert r2.status == "pending"


def test_update_reminder_does_not_treat_task_number_as_id(test_db):
    due = _future_iso(days=1)
    new_due = _future_iso(days=2)
    reminder.create_reminder(message="buy 2 apples", due_at=due, user_id=1)
    reminder.create_reminder(message="call mom", due_at=due, user_id=1)

    res = reminder.update_reminder(message="buy 2 apples", due_at=new_due, user_id=1)
    assert res.startswith("Successfully updated reminder: 'buy 2 apples' rescheduled for")
    assert not re.search(r"#\d+", res)


def test_cancel_reminder_sent_cannot_be_cancelled(test_db):
    due = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0, tzinfo=None).isoformat()
    reminder.create_reminder(message="pay bill", due_at=due, user_id=1)

    with test_db() as db:
        row = db.query(Reminder).filter(Reminder.id == 1).first()
        row.status = "sent"
        db.commit()

    # Non-pending reminders are excluded from cancel_reminder search
    res = reminder.cancel_reminder(message="pay bill", user_id=1)
    assert res == "No reminders found for you to cancel."


def test_cancel_reminder_validation_and_core_dispatch():
    assert reminder.cancel_reminder(message="test", user_id=None) == "Error cancelling reminder: 'user_id' is required."
    assert reminder.cancel_reminder(message="  ", user_id=1) == "Error cancelling reminder: 'message' is required."

    with patch.object(core, "cancel_reminder", return_value="Successfully cancelled reminder: 'gym'.") as mock_cancel:
        out = core._run_tool("cancel_reminder", {"message": "gym", "original_due_at": "18:00"}, user_id=9)

    mock_cancel.assert_called_once_with(
        message="gym", original_due_at="18:00", timezone="Asia/Kolkata", user_id=9
    )
    assert out == "Successfully cancelled reminder: 'gym'."


def test_cancel_all_reminders_empty_and_global_two_step(test_db):
    assert reminder.cancel_all_reminders(confirmed=False, user_id=1) == "You have no active reminders to cancel."

    due_1 = _future_iso(days=1, hour=10, minute=0)
    due_2 = _future_iso(days=2, hour=14, minute=45)
    due_sent = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0, tzinfo=None).isoformat()

    reminder.create_reminder(message="call mom", due_at=due_1, user_id=1)
    reminder.create_reminder(message="gym workout", due_at=due_2, user_id=1)
    reminder.create_reminder(message="old sent task", due_at=due_sent, user_id=1)

    with test_db() as db:
        sent_row = db.query(Reminder).filter(Reminder.id == 3).first()
        sent_row.status = "sent"
        db.commit()

    preview = reminder.cancel_all_reminders(confirmed=False, user_id=1)
    assert preview.startswith("CONFIRMATION_REQUIRED: Found 2 active reminder(s)")
    assert "'call mom'" in preview
    assert "'gym workout'" in preview

    with test_db() as db:
        assert db.query(Reminder).filter(Reminder.status == "pending").count() == 2

    done = reminder.cancel_all_reminders(confirmed=True, user_id=1)
    assert done == "Successfully cancelled 2 reminders."

    with test_db() as db:
        assert db.query(Reminder).filter(Reminder.status == "pending").count() == 0
        assert db.query(Reminder).filter(Reminder.status == "cancelled").count() == 2
        assert db.query(Reminder).filter(Reminder.id == 3).first().status == "sent"


def test_cancel_all_reminders_topic_date_and_time_scopes(test_db):
    d1 = (datetime.now(timezone.utc) + timedelta(days=1)).date()
    d2 = (datetime.now(timezone.utc) + timedelta(days=2)).date()

    reminder.create_reminder(message="morning gym", due_at=f"{d1.isoformat()}T07:00:00", user_id=1)
    reminder.create_reminder(message="evening gym", due_at=f"{d2.isoformat()}T18:45:00", user_id=1)
    reminder.create_reminder(message="team standup", due_at=f"{d1.isoformat()}T18:45:00", user_id=1)
    reminder.create_reminder(message="pay rent", due_at=f"{d2.isoformat()}T10:00:00", user_id=1)

    # Combined topic + date scope: only d1 gym
    res_combo = reminder.cancel_all_reminders(topic="gym", target_date=d1.isoformat(), confirmed=True, user_id=1)
    assert "Successfully cancelled 1 reminder: 'morning gym'" in res_combo

    # Time-of-day scope: 18:45 cancels remaining two 18:45 reminders (evening gym + team standup)
    res_time = reminder.cancel_all_reminders(target_date="18:45", confirmed=True, user_id=1)
    assert res_time == "Successfully cancelled 2 reminders."

    # Non-matching date should not touch remaining 'pay rent'
    d3 = (datetime.now(timezone.utc) + timedelta(days=5)).date()
    res_none = reminder.cancel_all_reminders(target_date=d3.isoformat(), confirmed=True, user_id=1)
    assert res_none == f"No active reminders found scheduled for {d3.isoformat()}."

    with test_db() as db:
        pending = db.query(Reminder).filter(Reminder.status == "pending").all()
        assert [r.message for r in pending] == ["pay rent"]


def test_cancel_all_reminders_invalid_date_and_core_dispatch(test_db):
    reminder.create_reminder(message="read book", due_at=_future_iso(days=1), user_id=1)
    bad = reminder.cancel_all_reminders(target_date="not-a-date", confirmed=True, user_id=1)
    assert bad.startswith("Invalid date or time filter")

    with patch.object(core, "cancel_all_reminders", return_value="Successfully cancelled 2 reminders.") as mock_all:
        out = core._run_tool(
            "cancel_all_reminders",
            {"topic": "gym", "target_date": "2026-12-19", "confirmed": True},
            user_id=5,
        )

    mock_all.assert_called_once_with(
        topic="gym",
        target_date="2026-12-19",
        confirmed=True,
        timezone="Asia/Kolkata",
        user_id=5,
    )
    assert out == "Successfully cancelled 2 reminders."
