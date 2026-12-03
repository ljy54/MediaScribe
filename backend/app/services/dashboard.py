from collections import Counter, defaultdict
from math import ceil
from uuid import UUID

from sqlalchemy import and_, case, func
from sqlmodel import col, select

from ..db.jobs import Job, JobStage, JobStatus
from ..db.session import get_engine, read_snapshot
from ..db.usage import UsageRecord
from .glossaries import translation_and_glossary_metrics
from .jobs import SAMPLE_RATE


def _latency(values: list[int]) -> dict:
    ordered = sorted(values)
    return {
        "samples": len(ordered),
        "p50_ms": ordered[ceil(len(ordered) * 0.5) - 1] if ordered else None,
        "p95_ms": ordered[ceil(len(ordered) * 0.95) - 1] if ordered else None,
    }


def workspace_summary(team_id: UUID) -> dict:
    # All panels describe the same committed state.
    with read_snapshot(get_engine()) as db:
        rows = db.exec(
            select(
                Job.status,
                Job.error_code,
                Job.audio_frames,
                Job.language,
                Job.created_at,
                Job.updated_at,
            ).where(Job.team_id == team_id, col(Job.parent_job_id).is_(None))
        ).all()
        stage_rows = db.exec(
            select(JobStage.stage, JobStage.started_at, JobStage.finished_at)
            .join(Job, JobStage.job_id == Job.id)
            .where(
                Job.team_id == team_id,
                col(Job.parent_job_id).is_(None),
                JobStage.finished_at.is_not(None),
                JobStage.status == "DONE",
            )
        ).all()
        usage = db.exec(
            select(
                UsageRecord.provider,
                UsageRecord.model,
                func.count(UsageRecord.id),
                func.count(UsageRecord.cost_microusd),
                func.sum(UsageRecord.cost_microusd),
                func.sum(UsageRecord.input_tokens),
                func.sum(UsageRecord.output_tokens),
                func.sum(UsageRecord.audio_ms),
                func.count(Job.id),
                func.count(case((Job.id.is_not(None), UsageRecord.cost_microusd))),
                func.sum(case((Job.id.is_not(None), UsageRecord.cost_microusd))),
            )
            .outerjoin(
                Job,
                and_(Job.id == UsageRecord.job_id, Job.team_id == UsageRecord.team_id),
            )
            .where(UsageRecord.team_id == team_id)
            .group_by(UsageRecord.provider, UsageRecord.model)
            .order_by(UsageRecord.provider, UsageRecord.model)
        ).all()
        translations = translation_and_glossary_metrics(db, team_id)

    counts = Counter(row.status for row in rows)
    failures = Counter(
        row.error_code or "UNKNOWN" for row in rows if row.status == JobStatus.FAILED
    )
    languages = Counter(row.language or "auto" for row in rows)
    duration = sum(row.audio_frames * 1000 // SAMPLE_RATE for row in rows)
    completed = counts[JobStatus.DONE] + counts[JobStatus.FAILED]
    by_stage: dict[str, list[int]] = defaultdict(list)
    for stage, start, finish in stage_rows:
        by_stage[stage.value].append(max(0, finish - start))

    calls = sum(row[2] for row in usage)
    priced = sum(row[3] for row in usage)
    cost = sum(row[4] or 0 for row in usage)
    job_calls = sum(row[8] for row in usage)
    priced_job_calls = sum(row[9] for row in usage)
    job_cost = sum(row[10] or 0 for row in usage)
    return {
        "jobs": {
            "total": len(rows),
            "done": counts[JobStatus.DONE],
            "failed": counts[JobStatus.FAILED],
            "canceled": counts[JobStatus.CANCELED],
            "success_rate": round(counts[JobStatus.DONE] / completed, 4)
            if completed
            else 1.0,
            "media_duration_ms": duration,
        },
        "latency": _latency(
            [
                max(0, r.updated_at - r.created_at)
                for r in rows
                if r.status in (JobStatus.DONE, JobStatus.FAILED)
            ]
        ),
        "stages": [
            {"stage": stage, **_latency(times)}
            for stage, times in sorted(by_stage.items())
        ],
        "failure_reasons": [
            {"code": code, "count": count}
            for code, count in sorted(
                failures.items(), key=lambda pair: (-pair[1], pair[0])
            )[:5]
        ],
        "job_languages": dict(sorted(languages.items())),
        "usage": {
            "calls": calls,
            "unpriced_calls": calls - priced,
            "cost_microusd": cost if priced else None,
            "cost_microusd_per_media_minute": round(job_cost * 60_000 / duration)
            if duration and job_calls and priced_job_calls == job_calls
            else None,
            "providers": [
                {
                    "provider": provider,
                    "model": model,
                    "calls": count,
                    "priced_calls": known,
                    "cost_microusd": value,
                    "input_tokens": prompt,
                    "output_tokens": completion,
                    "audio_ms": audio,
                }
                for provider, model, count, known, value, prompt, completion, audio, *_ in usage
            ],
        },
        **translations,
    }
