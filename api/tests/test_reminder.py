from datetime import datetime, timedelta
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


def test_create_and_cancel_single_reminder(test_db):
    due = (datetime.utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat()
    create_res = reminder.create_reminder(message="call dentist", due_at=due, user_id=1)
    assert "Successfully created reminder #1" in create_res

    cancel_res = reminder.cancel_reminder(message="dentist", user_id=1)
    assert cancel_res == "Successfully cancelled reminder #1: 'call dentist'."

    with test_db() as db:
        row = db.query(Reminder).filter(Reminder.id == 1).first()
        assert row.status == "cancelled"

    repeat_res = reminder.cancel_reminder(message="#1", user_id=1)
    assert repeat_res == "Reminder #1 ('call dentist') is already cancelled."


def test_cancel_reminder_ambiguity_and_id_resolution(test_db):
    due = (datetime.utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat()
    reminder.create_reminder(message="submit math report", due_at=due, user_id=1)
    reminder.create_reminder(message="submit physics report", due_at=due, user_id=1)

    ambiguous_res = reminder.cancel_reminder(message="submit report", user_id=1)
    assert "Multiple reminders match" in ambiguous_res
    assert "#1: 'submit math report'" in ambiguous_res
    assert "#2: 'submit physics report'" in ambiguous_res

    resolved_res = reminder.cancel_reminder(message="#2", user_id=1)
    assert resolved_res == "Successfully cancelled reminder #2: 'submit physics report'."

    with test_db() as db:
        r1 = db.query(Reminder).filter(Reminder.id == 1).first()
        r2 = db.query(Reminder).filter(Reminder.id == 2).first()
        assert r1.status == "pending"
        assert r2.status == "cancelled"


def test_update_reminder_does_not_treat_task_number_as_id(test_db):
    due = (datetime.utcnow() + timedelta(days=1)).replace(microsecond=0).isoformat()
    new_due = (datetime.utcnow() + timedelta(days=2)).replace(microsecond=0).isoformat()
    reminder.create_reminder(message="buy 2 apples", due_at=due, user_id=1)
    reminder.create_reminder(message="call mom", due_at=due, user_id=1)

    res = reminder.update_reminder(message="buy 2 apples", due_at=new_due, user_id=1)
    assert "Successfully updated reminder #1: 'buy 2 apples'" in res


def test_cancel_reminder_sent_cannot_be_cancelled(test_db):
    due = (datetime.utcnow() - timedelta(hours=1)).replace(microsecond=0).isoformat()
    reminder.create_reminder(message="pay bill", due_at=due, user_id=1)

    with test_db() as db:
        row = db.query(Reminder).filter(Reminder.id == 1).first()
        row.status = "sent"
        db.commit()

    res = reminder.cancel_reminder(message="#1", user_id=1)
    assert res == "Reminder #1 ('pay bill') was already sent and cannot be cancelled."


def test_cancel_reminder_validation_and_core_dispatch():
    assert reminder.cancel_reminder(message="test", user_id=None) == "Error cancelling reminder: 'user_id' is required."
    assert reminder.cancel_reminder(message="  ", user_id=1) == "Error cancelling reminder: 'message' is required."

    with patch.object(core, "cancel_reminder", return_value="Successfully cancelled reminder #5: 'gym'.") as mock_cancel:
        out = core._run_tool("cancel_reminder", {"message": "#5"}, user_id=9)

    mock_cancel.assert_called_once_with(message="#5", user_id=9)
    assert out == "Successfully cancelled reminder #5: 'gym'."
