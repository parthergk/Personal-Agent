import datetime
import re
from typing import Optional
try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None

from db.session import SessionLocal, Base, engine
from db.models.reminder import Reminder

# Create tables if they do not exist
Base.metadata.create_all(bind=engine)

_STOPWORDS = {
    "the", "a", "an", "to", "for", "of", "in", "on", "at",
    "my", "reminder", "time", "please", "tomorrow", "today",
}


def _resolve_zone(tz_name: Optional[str]) -> tuple[str, Optional["ZoneInfo"]]:
    candidate = (tz_name or "").strip() or "Asia/Kolkata"
    if ZoneInfo is None:
        return candidate, None
    try:
        return candidate, ZoneInfo(candidate)
    except Exception:
        return "Asia/Kolkata", ZoneInfo("Asia/Kolkata")


def _parse_due_at_utc(time_str: str, timezone: Optional[str] = "Asia/Kolkata") -> tuple[datetime.datetime, str]:
    """
    Parses an ISO-8601 datetime string, attaches the given timezone if naive,
    and returns (due_at_utc_naive, tz_name).
    """
    tz_name, zone = _resolve_zone(timezone)
    dt = datetime.datetime.fromisoformat(time_str)

    if dt.tzinfo is None and zone is not None:
        dt = dt.replace(tzinfo=zone)

    if dt.tzinfo is not None:
        dt = dt.astimezone(datetime.timezone.utc)
    return dt.replace(tzinfo=None), tz_name


def _format_local_due(due_at_utc: datetime.datetime, tz_name: Optional[str] = "Asia/Kolkata") -> str:
    """
    Formats a naive UTC datetime into a readable local date/time string without exposing DB IDs.
    """
    tz_label = tz_name or "Asia/Kolkata"
    if ZoneInfo is not None:
        try:
            local_dt = due_at_utc.replace(tzinfo=datetime.timezone.utc).astimezone(ZoneInfo(tz_label))
            return f"{local_dt.strftime('%d %b %Y, %I:%M %p')} ({tz_label})"
        except Exception:
            pass
    return f"{due_at_utc.strftime('%d %b %Y, %I:%M %p')} UTC"


def _to_local_dt(due_at_utc: datetime.datetime, tz_name: Optional[str]) -> datetime.datetime:
    if ZoneInfo is not None and tz_name:
        try:
            return due_at_utc.replace(tzinfo=datetime.timezone.utc).astimezone(ZoneInfo(tz_name))
        except Exception:
            pass
    return due_at_utc


def _to_local_hm(due_at_utc: datetime.datetime, tz_name: Optional[str]) -> tuple[int, int]:
    local_dt = _to_local_dt(due_at_utc, tz_name)
    return local_dt.hour, local_dt.minute


def _parse_time_only(raw: str) -> Optional[datetime.time]:
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p", "%I %p", "%I%p"):
        try:
            return datetime.datetime.strptime(raw.upper(), fmt).time()
        except ValueError:
            continue
    return None


def _filter_by_date_or_time(
    candidates: list[Reminder],
    date_or_time: Optional[str],
    timezone: Optional[str] = "Asia/Kolkata",
    strict: bool = False,
) -> tuple[list[Reminder], Optional[str]]:
    """
    Filters `candidates` by a date ('YYYY-MM-DD'), full ISO datetime, or time-of-day ('HH:MM' / '6:45 PM').
    When `strict=True`, invalid strings return an error and 0 matches remain empty (never falls back).
    """
    raw = (date_or_time or "").strip()
    if not raw:
        return candidates, None

    # 1. Pure calendar date: YYYY-MM-DD
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            target_date = datetime.date.fromisoformat(raw)
        except ValueError:
            if strict:
                return [], f"Invalid date filter '{date_or_time}'."
            return candidates, None
        matched = [
            r for r in candidates
            if _to_local_dt(r.due_at, r.timezone or timezone).date() == target_date
        ]
        return matched, None

    # 2. Full ISO-8601 datetime
    try:
        target_utc, _ = _parse_due_at_utc(raw, timezone)
        exact = [r for r in candidates if abs((r.due_at - target_utc).total_seconds()) < 60]
        if exact or strict:
            return exact, None
        target_local = _to_local_dt(target_utc, timezone)
        hm_matches = [
            r for r in candidates
            if _to_local_hm(r.due_at, r.timezone or timezone) == (target_local.hour, target_local.minute)
        ]
        return (hm_matches or candidates), None
    except ValueError:
        pass

    # 3. Time-of-day only
    parsed_t = _parse_time_only(raw)
    if parsed_t is not None:
        hm_matches = [
            r for r in candidates
            if _to_local_hm(r.due_at, r.timezone or timezone) == (parsed_t.hour, parsed_t.minute)
        ]
        if strict:
            return hm_matches, None
        return (hm_matches or candidates), None

    if strict:
        return [], f"Invalid date or time filter '{date_or_time}'. Expected YYYY-MM-DD, YYYY-MM-DDTHH:MM:SS, or HH:MM."
    return candidates, None


def _score_reminder_matches(candidates: list[Reminder], query_text: str) -> list[tuple[Reminder, int]]:
    """
    Scores candidate reminders against `query_text` using exact, substring, and token overlap.
    """
    clean_query = query_text.lower().strip()
    query_tokens = [w for w in re.findall(r"\w+", clean_query) if w not in _STOPWORDS]
    if not query_tokens:
        query_tokens = re.findall(r"\w+", clean_query)

    scored_candidates: list[tuple[Reminder, int]] = []
    for rem in candidates:
        rem_text = rem.message.strip().lower()
        rem_tokens = [w for w in re.findall(r"\w+", rem_text) if w not in _STOPWORDS]
        if not rem_tokens:
            rem_tokens = re.findall(r"\w+", rem_text)

        score = 0
        if rem_text == clean_query:
            score = 100
        elif clean_query in rem_text or rem_text in clean_query:
            score = 80
        else:
            common = set(query_tokens) & set(rem_tokens)
            if common:
                score = 40 + len(common) * 10

        if score > 0:
            scored_candidates.append((rem, score))

    return scored_candidates


def _find_target_reminder(
    db,
    user_id: int,
    reminder_text: str,
    original_due_at: Optional[str] = None,
    timezone: Optional[str] = "Asia/Kolkata",
    action_verb: str = "update",
    allow_fallback_all: bool = True,
) -> tuple[Optional[Reminder], Optional[str]]:
    """
    Resolves a single Reminder belonging to `user_id` using:
      - Single active reminder auto-selection
      - Optional scheduled time narrowing (`original_due_at`)
      - Keyword overlap scoring with ambiguity detection

    Returns (reminder, None) on unique match, or (None, message_for_llm) otherwise.
    Never exposes internal database IDs in returned strings.
    """
    candidates = (
        db.query(Reminder)
        .filter(Reminder.user_id == user_id, Reminder.status == "pending")
        .order_by(Reminder.due_at.asc())
        .all()
    )

    if not candidates and allow_fallback_all:
        candidates = (
            db.query(Reminder)
            .filter(Reminder.user_id == user_id)
            .order_by(Reminder.created_at.desc())
            .all()
        )

    if not candidates:
        return None, f"No reminders found for you to {action_verb}."

    candidates, _ = _filter_by_date_or_time(candidates, original_due_at, timezone, strict=False)

    if len(candidates) == 1:
        return candidates[0], None

    scored_candidates = _score_reminder_matches(candidates, reminder_text)

    if not scored_candidates:
        active_list = "\n".join(
            [f"- '{r.message}' (scheduled for {_format_local_due(r.due_at, r.timezone)})" for r in candidates[:5]]
        )
        return None, (
            f"No reminder matching '{reminder_text}' was found. "
            f"Here are your current active reminders:\n{active_list}\n"
            f"Please tell me which one you'd like to {action_verb}."
        )

    scored_candidates.sort(key=lambda x: x[1], reverse=True)
    top_score = scored_candidates[0][1]
    top_matches = [rem for rem, score in scored_candidates if score == top_score]

    if len(top_matches) > 1:
        options = "\n".join(
            [f"- '{r.message}' (scheduled for {_format_local_due(r.due_at, r.timezone)})" for r in top_matches]
        )
        return None, (
            f"Multiple reminders match your request '{reminder_text}':\n{options}\n"
            f"Please clarify which reminder you want to {action_verb}."
        )

    return scored_candidates[0][0], None


def create_reminder(
    message: str = None,
    due_at: str = None,
    timezone: str = "Asia/Kolkata",
    user_id: int = None,
) -> str:
    """
    Creates a reminder and saves it using SQLAlchemy according to the Reminder model.
    due_at is converted and stored in UTC.
    """
    if not user_id:
        return "Error creating reminder: 'user_id' is required."

    reminder_text = message
    if not reminder_text:
        return "Error creating reminder: 'message' is required."

    time_str = due_at
    if not time_str:
        return "Error creating reminder: 'due_at' is required."

    db = SessionLocal()
    try:
        due_at_utc, tz_name = _parse_due_at_utc(time_str, timezone)

        db_reminder = Reminder(
            user_id=user_id,
            message=reminder_text,
            due_at=due_at_utc,
            timezone=tz_name,
            status="pending",
            attempts=0,
        )
        db.add(db_reminder)
        db.commit()
        db.refresh(db_reminder)

        return f"Successfully created reminder: '{reminder_text}' scheduled for {_format_local_due(due_at_utc, tz_name)}."
    except Exception as e:
        db.rollback()
        return f"Error creating reminder: {str(e)}"
    finally:
        db.close()


def update_reminder(
    message: str = None,
    due_at: str = None,
    original_due_at: str = None,
    timezone: str = "Asia/Kolkata",
    user_id: int = None,
) -> str:
    """
    Updates the due_at time for an existing reminder belonging to the user.
    """
    if not user_id:
        return "Error updating reminder: 'user_id' is required."

    reminder_text = (message or "").strip()
    if not reminder_text:
        return "Error updating reminder: 'message' is required."

    time_str = due_at
    if not time_str:
        return "Error updating reminder: 'due_at' is required."

    db = SessionLocal()
    try:
        due_at_utc, tz_name = _parse_due_at_utc(time_str, timezone)

        best_match, err_msg = _find_target_reminder(
            db,
            user_id,
            reminder_text,
            original_due_at=original_due_at,
            timezone=tz_name,
            action_verb="reschedule",
            allow_fallback_all=True,
        )
        if err_msg:
            return err_msg

        best_match.due_at = due_at_utc
        best_match.timezone = tz_name
        best_match.status = "pending"
        best_match.locked_until = None
        best_match.attempts = 0
        db.commit()
        db.refresh(best_match)

        return (
            f"Successfully updated reminder: '{best_match.message}' "
            f"rescheduled for {_format_local_due(due_at_utc, tz_name)}."
        )
    except Exception as e:
        db.rollback()
        return f"Error updating reminder: {str(e)}"
    finally:
        db.close()


def cancel_reminder(
    message: str = None,
    original_due_at: str = None,
    timezone: str = "Asia/Kolkata",
    user_id: int = None,
) -> str:
    """
    Cancels an existing pending reminder belonging to the user by setting status='cancelled'.
    """
    if not user_id:
        return "Error cancelling reminder: 'user_id' is required."

    reminder_text = (message or "").strip()
    if not reminder_text:
        return "Error cancelling reminder: 'message' is required."

    db = SessionLocal()
    try:
        best_match, err_msg = _find_target_reminder(
            db,
            user_id,
            reminder_text,
            original_due_at=original_due_at,
            timezone=timezone,
            action_verb="cancel",
            allow_fallback_all=False,
        )
        if err_msg:
            return err_msg

        if best_match.status == "cancelled":
            return f"Reminder '{best_match.message}' is already cancelled."
        if best_match.status == "sent":
            return f"Reminder '{best_match.message}' was already sent and cannot be cancelled."

        best_match.status = "cancelled"
        best_match.locked_until = None
        db.commit()
        db.refresh(best_match)

        return (
            f"Successfully cancelled reminder: '{best_match.message}' "
            f"(was scheduled for {_format_local_due(best_match.due_at, best_match.timezone)})."
        )
    except Exception as e:
        db.rollback()
        return f"Error cancelling reminder: {str(e)}"
    finally:
        db.close()


def cancel_all_reminders(
    topic: Optional[str] = None,
    target_date: Optional[str] = None,
    confirmed: bool = False,
    timezone: str = "Asia/Kolkata",
    user_id: int = None,
) -> str:
    """
    Bulk-cancels pending reminders for `user_id` across global, topic, and/or date/time scopes.
    When `confirmed=False`, previews the matching reminders without modifying the database.
    """
    if not user_id:
        return "Error cancelling reminders: 'user_id' is required."

    topic_filter = (topic or "").strip()
    date_filter = (target_date or "").strip()

    db = SessionLocal()
    try:
        candidates = (
            db.query(Reminder)
            .filter(Reminder.user_id == user_id, Reminder.status == "pending")
            .order_by(Reminder.due_at.asc())
            .all()
        )

        if not candidates:
            return "You have no active reminders to cancel."

        if date_filter:
            candidates, err = _filter_by_date_or_time(
                candidates, date_filter, timezone, strict=True
            )
            if err:
                return err

        if topic_filter:
            candidates = [rem for rem, _ in _score_reminder_matches(candidates, topic_filter)]

        if not candidates:
            scope_parts = []
            if topic_filter:
                scope_parts.append(f"matching '{topic_filter}'")
            if date_filter:
                scope_parts.append(f"scheduled for {date_filter}")
            scope_desc = " ".join(scope_parts) or "in that scope"
            return f"No active reminders found {scope_desc}."

        if not confirmed:
            preview_lines = [
                f"- '{r.message}' (scheduled for {_format_local_due(r.due_at, r.timezone)})"
                for r in candidates[:5]
            ]
            if len(candidates) > 5:
                preview_lines.append(f"...and {len(candidates) - 5} more.")
            preview = "\n".join(preview_lines)
            return (
                f"CONFIRMATION_REQUIRED: Found {len(candidates)} active reminder(s) to cancel:\n"
                f"{preview}\n"
                f"Ask the user to confirm before cancelling all {len(candidates)} reminder(s)."
            )

        for rem in candidates:
            rem.status = "cancelled"
            rem.locked_until = None
        db.commit()

        if len(candidates) == 1:
            rem = candidates[0]
            return (
                f"Successfully cancelled 1 reminder: '{rem.message}' "
                f"(was scheduled for {_format_local_due(rem.due_at, rem.timezone)})."
            )
        return f"Successfully cancelled {len(candidates)} reminders."
    except Exception as e:
        db.rollback()
        return f"Error cancelling reminders: {str(e)}"
    finally:
        db.close()