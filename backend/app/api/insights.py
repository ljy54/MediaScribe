from __future__ import annotations

import datetime as dt
import logging
from collections import Counter
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Response
from sqlmodel import Session, func, select

from .access import Editor, Workspace
from .workspace_route import WorkspaceRoute

from ..db.session import get_engine
from ..models import (
    Feedback,
    FeedbackCreate,
    FeedbackDelete,
    Meeting,
)
from ..services.legacy_meetings import (
    _os_family,
)

router = APIRouter(route_class=WorkspaceRoute)
LOGGER = logging.getLogger(__name__)


@router.post("/api/feedback", status_code=201)
def create_feedback(body: FeedbackCreate, access: Editor):
    with Session(get_engine()) as db:
        meeting = db.get(Meeting, body.meeting_id)
        if not meeting or meeting.team_id != access.team_id:
            raise HTTPException(status_code=404, detail="Meeting not found")

        # Handle feature suggestions, which can have multiple entries
        if body.feedback_type == "feature_suggestion":
            if body.suggestion_text and body.suggestion_text.strip():
                suggestion_entry = Feedback(
                    meeting_id=body.meeting_id,
                    feedback_type="feature_suggestion",
                    suggestion_text=body.suggestion_text.strip(),
                )
                db.add(suggestion_entry)
                db.commit()
                return {"ok": True, "message": "Suggestion received"}
            else:
                # No text provided for suggestion, so do nothing.
                return Response(status_code=204)

        # Handle standard feedback types, which should be unique per meeting
        else:
            existing_feedback = db.exec(
                select(Feedback).where(
                    Feedback.meeting_id == body.meeting_id,
                    Feedback.feedback_type == body.feedback_type,
                )
            ).first()

            if existing_feedback:
                LOGGER.warning(
                    "Ignoring duplicate feedback for meeting %s, type %s",
                    body.meeting_id,
                    body.feedback_type,
                )
                return {"ok": True, "message": "Feedback already exists"}

            new_feedback = Feedback(
                meeting_id=body.meeting_id, feedback_type=body.feedback_type
            )
            db.add(new_feedback)
            db.commit()
            return {"ok": True, "message": "Feedback received"}


@router.delete("/api/feedback", status_code=200)
def delete_feedback_by_type(body: FeedbackDelete, access: Editor):
    """
    Un-toggle one of the standard feedback types on a meeting you own.

    This is the only way feedback is ever removed over the API. The dashboard
    used to be able to delete any entry by id and flip its status; it is a
    public page, so it can no longer change anything.
    """
    with Session(get_engine()) as db:
        meeting = db.get(Meeting, body.meeting_id)
        if not meeting or meeting.team_id != access.team_id:
            raise HTTPException(status_code=404, detail="Meeting not found")

        feedback_to_delete = db.exec(
            select(Feedback).where(
                Feedback.meeting_id == body.meeting_id,
                Feedback.feedback_type == body.feedback_type,
                Feedback.feedback_type != "feature_suggestion",
            )
        ).first()

        if feedback_to_delete:
            db.delete(feedback_to_delete)
            db.commit()
            return {"ok": True, "message": "Feedback deleted"}
        else:
            # It's okay if the feedback is already gone.
            return {"ok": True, "message": "Feedback not found, nothing to delete"}


@router.get("/api/dashboard/stats")
def get_dashboard_stats(access: Workspace):
    with Session(get_engine()) as db:
        today = dt.date.today()
        start_of_today = dt.datetime.combine(today, dt.time.min)
        total_summaries = (
            db.scalar(select(func.count(Meeting.id)).where(Meeting.team_id == access.team_id).where(Meeting.team_id == access.team_id, Meeting.done.is_(True))) or 0
        )
        total_words = (
            db.scalar(
                select(func.sum(Meeting.word_count)).where(Meeting.team_id == access.team_id).where(
                    Meeting.word_count.is_not(None)
                )
            )
            or 0
        )
        total_duration_sec = (
            db.scalar(
                select(func.sum(Meeting.duration_seconds)).where(Meeting.team_id == access.team_id).where(
                    Meeting.duration_seconds.is_not(None)
                )
            )
            or 0
        )
        summaries_today = (
            db.scalar(
                select(func.count(Meeting.id)).where(Meeting.team_id == access.team_id).where(
                    Meeting.done.is_(True), Meeting.started_at >= start_of_today
                )
            )
            or 0
        )
        words_today = (
            db.scalar(
                select(func.sum(Meeting.word_count)).where(Meeting.team_id == access.team_id).where(
                    Meeting.word_count.is_not(None),
                    Meeting.started_at >= start_of_today,
                )
            )
            or 0
        )
        duration_today_sec = (
            db.scalar(
                select(func.sum(Meeting.duration_seconds)).where(Meeting.team_id == access.team_id).where(
                    Meeting.duration_seconds.is_not(None),
                    Meeting.started_at >= start_of_today,
                )
            )
            or 0
        )
        user_agent_results = db.exec(
            select(Meeting.user_agent).where(Meeting.team_id == access.team_id).where(Meeting.user_agent.is_not(None))
        ).all()
        device_counts = Counter(_os_family(ua) for ua in user_agent_results)

        feedback_counts_query = db.exec(
            select(Feedback.feedback_type, func.count(Feedback.id))
            .join(Meeting, Feedback.meeting_id == Meeting.id).where(Meeting.team_id == access.team_id)
            .where(Feedback.feedback_type != "feature_suggestion")
            .group_by(Feedback.feedback_type)
        ).all()
        feedback_counts = {ftype: count for ftype, count in feedback_counts_query}

        suggestions_query = db.exec(
            select(Feedback)
            .join(Meeting, Feedback.meeting_id == Meeting.id).where(Meeting.team_id == access.team_id)
            .where(Feedback.feedback_type == "feature_suggestion")
            .where(Feedback.suggestion_text.is_not(None))
            .order_by(Feedback.created_at.desc())
        ).all()
        feature_suggestions = [
            {
                "id": f.id,
                "suggestion": f.suggestion_text,
                "submitted_at": f.created_at,
                "status": f.status,
            }
            for f in suggestions_query
        ]

        all_feedback_query = db.exec(
            select(Feedback, Meeting.started_at)
            .join(Meeting, Feedback.meeting_id == Meeting.id).where(Meeting.team_id == access.team_id)
            .order_by(Meeting.started_at.desc(), Feedback.created_at.desc())
        ).all()
        # One entry per meeting, keyed internally only; the key never leaves.
        feedback_log: dict[str, dict] = {}
        for feedback, started_at in all_feedback_query:
            entry = feedback_log.setdefault(
                str(feedback.meeting_id), {"started_at": started_at, "feedback": []}
            )
            entry["feedback"].append(
                {
                    "id": feedback.id,
                    "type": feedback.feedback_type,
                    "suggestion": feedback.suggestion_text,
                    "created_at": feedback.created_at,
                    "status": feedback.status,
                }
            )

        meetings_by_day = db.exec(
            select(func.date(Meeting.started_at), func.count(Meeting.id))
            .where(Meeting.team_id == access.team_id).group_by(func.date(Meeting.started_at))
            .order_by(func.date(Meeting.started_at))
            .limit(90)
        ).all()

        # --- New Interesting Stats ---
        avg_summary_words = (
            db.scalar(
                select(func.avg(Meeting.word_count)).where(Meeting.team_id == access.team_id).where(
                    Meeting.word_count.is_not(None)
                )
            )
            or 0
        )

        time_rows = db.exec(
            select(Meeting.started_at, Meeting.timezone).where(Meeting.team_id == access.team_id, Meeting.done.is_(True))
        ).all()
        hour_counts: Counter = Counter()
        for started_at, tz_str in time_rows:
            try:
                tz = ZoneInfo(tz_str) if tz_str else ZoneInfo("UTC")
            except ZoneInfoNotFoundError:
                tz = ZoneInfo("UTC")
            local_dt = started_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
            hour_counts[local_dt.hour] += 1
        busiest_hour = (
            f"{max(hour_counts, key=hour_counts.get):02d}:00" if hour_counts else "N/A"
        )

        # --- Summary Length Distribution ---
        LENGTH_LABELS = {
            "briefing": "Briefing",
            "essence": "Essence",
            "recap": "Recap",
            "narrative": "Narrative",
            "minutes": "Minutes",
            # legacy fallback
            "auto": "Narrative",
        }
        length_rows = db.exec(
            select(Meeting.summary_length, func.count(Meeting.id))
            .where(Meeting.team_id == access.team_id, Meeting.done.is_(True))
            .where(Meeting.summary_length.is_not(None))
            .group_by(Meeting.summary_length)
        ).all()
        length_distribution = {
            LENGTH_LABELS.get(raw, raw): count for raw, count in length_rows
        }

        # --- Language Distribution ---
        lang_rows = db.exec(
            select(
                Meeting.summary_language_mode,
                Meeting.summary_custom_language,
                func.count(Meeting.id),
            )
            .where(Meeting.team_id == access.team_id, Meeting.done.is_(True))
            .where(Meeting.summary_language_mode.is_not(None))
            .group_by(Meeting.summary_language_mode, Meeting.summary_custom_language)
        ).all()
        language_distribution: dict[str, int] = {}
        for mode, custom_lang, count in lang_rows:
            if mode == "auto":
                label = "Auto-detect"
            elif mode == "english":
                label = "English"
            elif mode == "custom" and custom_lang:
                label = custom_lang
            else:
                label = mode
            language_distribution[label] = language_distribution.get(label, 0) + count

    return {
        "all_time": {
            "total_summaries": total_summaries,
            "total_words": total_words,
            "total_duration_seconds": total_duration_sec,
        },
        "today": {
            "total_summaries": summaries_today,
            "total_words": words_today,
            "total_duration_seconds": duration_today_sec,
        },
        "device_distribution": dict(device_counts),
        "feedback_counts": feedback_counts,
        "feature_suggestions": feature_suggestions,
        "feedback_log": list(feedback_log.values()),
        "usage_timeline": [
            {"date": str(date), "count": count} for date, count in meetings_by_day
        ],
        "interesting_facts": {
            "avg_summary_words": round(avg_summary_words),
            "busiest_hour": busiest_hour,
        },
        "length_distribution": length_distribution,
        "language_distribution": language_distribution,
    }
