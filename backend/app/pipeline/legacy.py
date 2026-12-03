from __future__ import annotations

import json
import logging
import math
import os
import subprocess
import tempfile
import threading
import time
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from sqlmodel import Session, func, select

from .. import diarization
from ..db.session import get_engine as get_db_engine
from ..models import Meeting, MeetingChunk
from ..services.usage import measure_meeting
from ..providers.asr import ChunkTranscription, get_asr_provider
from ..services.summaries import (
    TOO_BRIEF,
    detect_language_local,
    generate_title_for_meeting,
    resolve_target_language,
    summarise_transcript_in_worker,
    translate_text,
)

LOGGER = logging.getLogger(__name__)


_executor: ThreadPoolExecutor | None = None


def set_executor(executor: ThreadPoolExecutor | None) -> None:
    global _executor
    _executor = executor


def get_executor() -> ThreadPoolExecutor:
    if _executor is None:
        raise RuntimeError("The meeting executor has not started.")
    return _executor


_finalizing: set[uuid.UUID] = set()
_finalizing_lock = threading.Lock()


BACKFILL_BATCH_SECONDS = 600


def transcribe_webm_chunk_in_worker(chunk_path_str: str) -> ChunkTranscription:
    """Transcribe a live chunk or a decoded upload window."""
    chunk_path = Path(chunk_path_str)
    try:
        return get_asr_provider().transcribe(chunk_path)
    except Exception:
        LOGGER.exception("Failed to transcribe %s", chunk_path.name)
        return ChunkTranscription(text="")


def rebuild_full_transcript(
    db_session: Session, meeting_id_uuid: uuid.UUID
) -> tuple[str, int]:
    chunks = db_session.exec(
        select(MeetingChunk.text)
        .where(MeetingChunk.meeting_id == meeting_id_uuid)
        .where(MeetingChunk.text.is_not(None))
        .order_by(MeetingChunk.chunk_index)
    ).all()
    transcript_text = " ".join(text for text in chunks if text).strip()
    return transcript_text, len(chunks)


def finalize_meeting_processing(
    db: Session, mtg: Meeting, *, rediarize: bool = False
) -> None:
    """Serialized entry point for `_finalize_meeting_processing`.

    A second caller for a meeting already being finalized returns immediately
    rather than queueing: whatever it wanted done is what the in-flight run is
    already doing.
    """
    with _finalizing_lock:
        if mtg.id in _finalizing:
            LOGGER.info(
                "Meeting %s is already being finalized; skipping duplicate run.",
                mtg.id,
            )
            return
        _finalizing.add(mtg.id)
    try:
        _finalize_meeting_processing(db, mtg, rediarize=rediarize)
    finally:
        with _finalizing_lock:
            _finalizing.discard(mtg.id)


def _finalize_meeting_processing(
    db: Session, mtg: Meeting, *, rediarize: bool = False
) -> None:
    """Build the transcript, summarize it, and title the meeting.

    `rediarize` forces the audio back through the diarization pipeline. It is
    for the explicit "find speakers" action only. Everything else — a fresh
    recording, and every regenerate — leaves that decision to
    `mtg.diarization_attempted`, so changing a summary setting re-summarizes
    without re-decoding an hour of audio.
    """
    LOGGER.info("Meeting %s: Finalizing. Building transcript and summarizing.", mtg.id)
    plain_transcript, num_chunks = rebuild_full_transcript(db, mtg.id)

    # Word count comes from the unlabelled text so the number stays comparable
    # with meetings recorded before diarization existed.
    word_count = len(plain_transcript.split()) if plain_transcript else 0

    final_transcript = plain_transcript
    duration_seconds = mtg.duration_seconds or num_chunks * 30

    # `rebuild_full_transcript` reassembles the *unlabelled* chunk texts, so a
    # transcript we have already produced — labelled by the browser, or by an
    # earlier diarization run — is strictly better. Reusing it is what makes a
    # regenerate cheap; without this, the only way to get the speaker names
    # back into the summary would be to diarize the audio all over again.
    stored_transcript = bool(mtg.transcript_text and mtg.transcript_text.strip())
    reuse_stored = (
        stored_transcript
        and not rediarize
        and (mtg.client_processing or mtg.diarization_attempted)
    )
    if reuse_stored:
        final_transcript = mtg.transcript_text
        if mtg.duration_seconds:
            duration_seconds = mtg.duration_seconds
        if mtg.processing_total is None:
            mtg.processing_total = 1

    should_diarize = (
        plain_transcript
        and diarization.is_enabled()
        and not mtg.client_processing
        # Never twice by accident: only a first pass, or an explicit re-run.
        and (rediarize or not mtg.diarization_attempted)
    )
    if should_diarize:
        # A fresh recording was transcribed live, so this run is diarize +
        # summarize. Reprocessing sets 3 before calling us.
        if mtg.processing_total is None:
            mtg.processing_total = 2
        mtg.processing_stage = "diarizing"
        # Claim the pass BEFORE running it, not after. The flag used to be set
        # only on the way out (below), which left a multi-minute window where a
        # second caller re-read it as False and started its own diarization of
        # the same audio. That is not merely wasted work: each run holds the
        # whole recording in RAM, so two at once doubles peak memory. On
        # 2026-09-29 a 108-minute meeting finalized twice within two seconds
        # (the final chunk arriving, and a history sync regenerating), the
        # backend reached ~1.9 GB RSS and the host OOM-killer killed it.
        mtg.diarization_attempted = True
        db.add(mtg)
        db.commit()  # publish the stage and the claim before a multi-minute job

        chunk_rows = db.exec(
            select(
                MeetingChunk.chunk_index,
                MeetingChunk.text,
                MeetingChunk.segments_json,
                MeetingChunk.path,
            )
            .where(MeetingChunk.meeting_id == mtg.id)
            .order_by(MeetingChunk.chunk_index)
        ).all()

        result = diarization.diarize_meeting(
            [(r.chunk_index, Path(r.path)) for r in chunk_rows if r.path],
            [(r.chunk_index, r.text, r.segments_json) for r in chunk_rows],
        )
        if result:
            final_transcript, speakers, audio_seconds = result
            mtg.speaker_count = speakers
            # Real decoded length; chunk_count * 30 is only a guess.
            duration_seconds = int(round(audio_seconds))

    mtg.transcript_text = final_transcript

    if final_transcript:
        # An on-device transcript may hold text the chunk rows never got.
        mtg.word_count = word_count or len(final_transcript.split())
        mtg.duration_seconds = duration_seconds

        mtg.processing_stage = "summarizing"
        if mtg.processing_total is None:
            mtg.processing_total = 1  # diarization skipped; summarizing only
        db.add(mtg)
        db.commit()

        summary_md = summarise_transcript_in_worker(
            final_transcript,
            mtg.summary_length,
            mtg.summary_language_mode,
            mtg.summary_custom_language,
            mtg.context,
            meeting_date=mtg.started_at.strftime("%Y-%m-%d")
            if mtg.started_at
            else None,
            duration_seconds=duration_seconds,
        )
        mtg.summary_markdown = summary_md

        is_default_title = mtg.title.startswith("Recording ") or mtg.title.startswith(
            "Transcription of "
        )
        if (
            summary_md
            and not summary_md.startswith("Error:")
            and summary_md != TOO_BRIEF
            and is_default_title
        ):
            new_title = generate_title_for_meeting(summary_md, final_transcript)
            if new_title:
                mtg.title = new_title

        if not summary_md.startswith("Error:") and summary_md != TOO_BRIEF:
            LOGGER.info("Meeting %s summarized.", mtg.id)
    else:
        LOGGER.warning(
            "Meeting %s: Transcript text is empty, cannot generate summary.", mtg.id
        )
        mtg.word_count = 0
        mtg.duration_seconds = 0
        mtg.summary_markdown = (
            "Error: Transcript was empty, summary could not be generated."
        )

    mtg.processing_stage = None
    mtg.processing_total = None
    # Mark it seen even when diarization produced nothing (silent recording,
    # empty transcript) or was skipped entirely: the pipeline had its chance, so
    # the "find speakers" hint must not keep offering a re-run that would change
    # nothing. A diarizing run already claimed the flag above; this covers the
    # paths that never entered that branch.
    if diarization.is_enabled() and not mtg.client_processing:
        mtg.diarization_attempted = True
    mtg.done = True
    db.add(mtg)
    db.commit()


def meeting_audio_chunks(db: Session, meeting_id: uuid.UUID) -> list[MeetingChunk]:
    """
    Chunks whose audio is still on disk. Audio is only removed when a meeting is
    deleted, but meetings recorded before retention existed may have none — and
    without audio there is nothing to diarize.
    """
    chunks = db.exec(
        select(MeetingChunk)
        .where(MeetingChunk.meeting_id == meeting_id)
        .order_by(MeetingChunk.chunk_index)
    ).all()

    available = []
    for chunk in chunks:
        if not chunk.path:
            continue
        try:
            path = Path(chunk.path)
            # The final chunk is an empty signalling blob; ignore those.
            if path.exists() and path.stat().st_size > 100:
                available.append(chunk)
        except OSError:
            continue
    return available


def has_meeting_audio(db: Session, meeting_id: uuid.UUID) -> bool:
    """
    Whether any chunk audio survives, without paying for the full list.

    Called on every meeting fetch (including polls), so it must stay cheap:
    one query for a single chunk path, then one directory scan that stops at
    the first usable file. Statting every chunk cost ~100ms on a 721-chunk
    meeting locally, and far more over a bind mount.
    """
    first = db.exec(
        select(MeetingChunk.path)
        .where(MeetingChunk.meeting_id == meeting_id)
        .where(MeetingChunk.path.is_not(None))
        .limit(1)
    ).first()
    if not first:
        return False

    try:
        with os.scandir(Path(first).parent) as entries:
            for entry in entries:
                if entry.name.endswith(".webm") and entry.stat().st_size > 100:
                    return True
    except OSError:
        return False
    return False


def _decode_chunk_pcm(path: str):
    """Decode one chunk to float32 mono 16k, or None if it holds no audio."""
    proc = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(diarization.SAMPLE_RATE),
            "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        LOGGER.warning("No decodable audio in %s", Path(path).name)
        return None
    return np.frombuffer(proc.stdout, dtype=np.float32)


def rebuild_timings_in_batches(db: Session, chunks: list[MeetingChunk]) -> float:
    """
    Recover segment timings by re-transcribing the audio in fixed-length windows.

    Windows follow the audio timeline across chunk boundaries. Store segment
    timings on their original chunks and return the decoded duration in seconds.
    """
    sample_rate = diarization.SAMPLE_RATE

    with tempfile.TemporaryDirectory(prefix="meetscribe-backfill-") as tmp:
        tmp_dir = Path(tmp)
        raw_path = tmp_dir / "all.f32"

        # Decode once to disk, remembering where each chunk sits on the timeline.
        spans: list[tuple[MeetingChunk, float, float]] = []
        cursor = 0  # samples
        with raw_path.open("wb") as out:
            for chunk in chunks:
                pcm = _decode_chunk_pcm(chunk.path)
                if pcm is None or pcm.size == 0:
                    continue
                pcm.tofile(out)
                spans.append(
                    (chunk, cursor / sample_rate, (cursor + len(pcm)) / sample_rate)
                )
                cursor += len(pcm)

        if not spans or cursor == 0:
            LOGGER.warning("No decodable audio; cannot rebuild timings.")
            return 0.0

        window_samples = int(BACKFILL_BATCH_SECONDS * sample_rate)
        window_count = math.ceil(cursor / window_samples)
        LOGGER.info(
            "Re-transcribing %.1f min as %d window(s) of up to %d min.",
            cursor / sample_rate / 60,
            window_count,
            BACKFILL_BATCH_SECONDS // 60,
        )

        per_chunk: dict[int, list[dict]] = {}
        covered: list[tuple[float, float]] = []
        failures = 0

        for index in range(window_count):
            offset = index * window_samples
            count = min(window_samples, cursor - offset)
            samples = np.fromfile(
                raw_path, dtype=np.float32, count=count, offset=offset * 4
            )
            base = offset / sample_rate

            wav_path = tmp_dir / f"window_{index + 1:03d}.wav"
            with wave.open(str(wav_path), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(sample_rate)
                out.writeframes(
                    np.clip(samples * 32767.0, -32768, 32767).astype(np.int16).tobytes()
                )

            try:
                result = transcribe_webm_chunk_in_worker(str(wav_path))
            except Exception as exc:
                LOGGER.warning("Window %d could not be transcribed: %s", index + 1, exc)
                failures += 1
                continue
            finally:
                wav_path.unlink(missing_ok=True)

            if not result.segments:
                LOGGER.warning("Window %d returned no timings.", index + 1)
                failures += 1
                continue

            covered.append((base, base + count / sample_rate))
            for seg in result.segments:
                seg_start = base + float(seg.get("start") or 0.0)
                seg_end = base + float(seg.get("end") or 0.0)
                for chunk, c_start, c_end in spans:
                    if c_start <= seg_start < c_end:
                        per_chunk.setdefault(chunk.chunk_index, []).append(
                            {
                                "start": seg_start - c_start,
                                "end": seg_end - c_start,
                                "text": seg.get("text") or "",
                            }
                        )
                        break

        if failures:
            LOGGER.error(
                "%d of %d transcription window(s) failed; their audio keeps whatever text it had.",
                failures,
                window_count,
            )

        # Only rewrite chunks whose audio a window actually covered — otherwise a
        # failed window would blank text we still have.
        for chunk, c_start, c_end in spans:
            if not any(
                w_start < c_end and c_start < w_end for w_start, w_end in covered
            ):
                continue
            segments = per_chunk.get(chunk.chunk_index, [])
            chunk.segments_json = json.dumps(segments) if segments else None
            chunk.text = " ".join(s["text"].strip() for s in segments).strip()
            db.add(chunk)
        db.commit()

    return cursor / sample_rate


@measure_meeting("DIARIZING")
def rediarize_meeting_in_worker(meeting_id_str: str, retranscribe: bool = True) -> None:
    """
    Re-run diarization and the summary for a meeting that already finished.

    Used for recordings made before speaker labels existed, and after changing
    the diarization settings. Meetings from before `segments_json` existed have
    no timings to merge against, so their chunks are transcribed again first.
    """
    engine = get_db_engine()
    meeting_id = uuid.UUID(meeting_id_str)

    try:
        with Session(engine) as db:
            mtg = db.get(Meeting, meeting_id)
            if not mtg:
                LOGGER.error("Meeting %s not found for re-diarization.", meeting_id_str)
                return

            chunks = meeting_audio_chunks(db, meeting_id)
            if not chunks:
                LOGGER.error(
                    "Meeting %s has no audio on disk; cannot re-diarize.",
                    meeting_id_str,
                )
                mtg.processing_stage = None
                mtg.done = True
                db.add(mtg)
                db.commit()
                return

            if retranscribe:
                missing = [c for c in chunks if not c.segments_json]
                if missing:
                    LOGGER.info(
                        "♻️  Meeting %s: rebuilding timings for %d chunk(s).",
                        meeting_id_str,
                        len(missing),
                    )
                    mtg.processing_stage = "transcribing"
                    mtg.processing_total = 3
                    db.add(mtg)
                    db.commit()

                    audio_seconds = rebuild_timings_in_batches(db, chunks)
                    if audio_seconds > 0:
                        mtg.duration_seconds = round(audio_seconds)

            LOGGER.info(
                "♻️  Meeting %s: re-running diarization and summary.", meeting_id_str
            )
            mtg.done = False
            mtg.summary_task_queued = False
            # From here on the server owns the transcript, even if the browser
            # produced the original one; finalize would otherwise keep it.
            mtg.client_processing = False
            finalize_meeting_processing(db, mtg, rediarize=True)
            LOGGER.info("✅ Meeting %s re-diarized.", meeting_id_str)

    except Exception:
        LOGGER.exception("Re-diarization failed for %s.", meeting_id_str)
        # Never leave the meeting stuck un-done, or the UI polls forever.
        try:
            with Session(engine) as db:
                mtg = db.get(Meeting, meeting_id)
                if mtg and not mtg.done:
                    mtg.processing_stage = None
                    mtg.done = True
                    db.add(mtg)
                    db.commit()
        except Exception:
            LOGGER.exception("Could not restore state for %s.", meeting_id_str)


@measure_meeting("TRANSCRIBING")
def process_transcription_and_summary(
    meeting_id_str: str, chunk_index: int, chunk_path_str: str
) -> None:
    engine = get_db_engine()
    meeting_id_uuid = uuid.UUID(meeting_id_str)

    for attempt in range(3):
        try:
            transcription = transcribe_webm_chunk_in_worker(chunk_path_str)
            with Session(engine) as db:
                mc = db.exec(
                    select(MeetingChunk).where(
                        MeetingChunk.meeting_id == meeting_id_uuid,
                        MeetingChunk.chunk_index == chunk_index,
                    )
                ).first()
                if not mc:
                    LOGGER.error(
                        "MeetingChunk not found for meeting %s, chunk %d.",
                        meeting_id_str,
                        chunk_index,
                    )
                    return
                mc.text = transcription.text
                mc.segments_json = (
                    json.dumps(transcription.segments)
                    if transcription.segments
                    else None
                )
                db.add(mc)
                db.commit()

                mtg = db.get(Meeting, meeting_id_uuid)
                if not mtg:
                    LOGGER.error(
                        "Meeting %s: object not found after transcribing chunk.",
                        meeting_id_str,
                    )
                    return

                transcribed_count = (
                    db.scalar(
                        select(func.count(MeetingChunk.id)).where(
                            MeetingChunk.meeting_id == meeting_id_uuid,
                            MeetingChunk.text.is_not(None),
                        )
                    )
                    or 0
                )
                effective_expected = (
                    mtg.expected_chunks
                    if mtg.expected_chunks is not None
                    else mtg.received_chunks
                )
                if (
                    not mtg.done
                    and mtg.final_received
                    and effective_expected > 0
                    and transcribed_count >= effective_expected
                ):
                    finalize_meeting_processing(db, mtg)
            return  # success
        except Exception as exc:
            LOGGER.error(
                "Error processing task for %s, chunk %d (attempt %d): %s",
                meeting_id_str,
                chunk_index,
                attempt + 1,
                exc,
                exc_info=True,
            )
            if attempt < 2:
                time.sleep(60)


@measure_meeting("SUMMARIZING")
def generate_summary_only(meeting_id_str: str) -> None:
    engine = get_db_engine()
    meeting_id = uuid.UUID(meeting_id_str)

    for attempt in range(3):
        try:
            with Session(engine) as db:
                mtg = db.get(Meeting, meeting_id)
                if not mtg:
                    LOGGER.error(
                        "Meeting %s not found for summary regen.", meeting_id_str
                    )
                    return
                if mtg.done:
                    LOGGER.info(
                        "Meeting %s already summarized. Aborting regen.", meeting_id_str
                    )
                    return
                LOGGER.info("♻️  Regenerating summary for meeting %s", meeting_id_str)
                finalize_meeting_processing(db, mtg)
                LOGGER.info("✅ Summary regenerated for meeting %s", meeting_id_str)
            return  # success
        except Exception as exc:
            LOGGER.error(
                "Error regenerating summary for %s (attempt %d): %s",
                meeting_id_str,
                attempt + 1,
                exc,
                exc_info=True,
            )
            if attempt < 2:
                time.sleep(60)


@measure_meeting("TRANSLATING")
def translate_meeting_markdown(
    meeting_id_str: str,
    language_mode: str,
    custom_language: str | None = None,
) -> None:
    """Translate a meeting's summary_markdown into the language `language_mode` asks for.

    Takes the mode rather than a language name so 'auto' can be resolved here,
    where the transcript is available, exactly as summarisation resolves it.
    """
    engine = get_db_engine()
    meeting_id = uuid.UUID(meeting_id_str)

    for attempt in range(3):
        try:
            with Session(engine) as db:
                meeting = db.get(Meeting, meeting_id)
                if not meeting:
                    LOGGER.error("Meeting %s not found for translation.", meeting_id)
                    return

                if not meeting.summary_markdown:
                    LOGGER.warning(
                        "No summary markdown to translate for meeting %s.", meeting_id
                    )
                    meeting.done = True
                    db.add(meeting)
                    db.commit()
                    return

                # For 'auto' the meeting's own language is the target, so detect
                # it from the transcript — falling back to the summary itself for
                # meetings stored without one.
                target_language = resolve_target_language(
                    language_mode,
                    custom_language,
                    meeting.transcript_text or meeting.summary_markdown,
                )
                LOGGER.info(
                    "Starting markdown translation for meeting %s to %s (mode=%s)",
                    meeting_id,
                    target_language,
                    language_mode,
                )

                if (
                    language_mode == "auto"
                    and detect_language_local(meeting.summary_markdown[:2000])
                    == target_language
                ):
                    # Already in the meeting's own language: re-translating it
                    # would only burn a model call and risk degrading the text.
                    LOGGER.info(
                        "Meeting %s summary is already in %s, skipping translation.",
                        meeting_id,
                        target_language,
                    )
                    meeting.done = True
                    db.add(meeting)
                    db.commit()
                    return

                translated = translate_text(
                    meeting.summary_markdown, target_language, meeting.context
                )
                meeting.summary_markdown = translated
                meeting.done = True
                db.add(meeting)
                db.commit()
                LOGGER.info(
                    "✅ Markdown translation complete for meeting %s", meeting_id
                )
            return
        except Exception as exc:
            LOGGER.error(
                "Markdown translation failed for %s (attempt %d): %s",
                meeting_id_str,
                attempt + 1,
                exc,
                exc_info=True,
            )
            if attempt < 2:
                time.sleep(60)

    # Every attempt failed. Mark the meeting done again so the frontend stops
    # polling — the original summary stays exactly as it was; a failed
    # translation must never cost the user their summary.
    try:
        with Session(engine) as db:
            meeting = db.get(Meeting, meeting_id)
            if meeting and not meeting.done:
                meeting.done = True
                db.add(meeting)
                db.commit()
    except Exception:
        LOGGER.exception(
            "Could not reset done flag for meeting %s after failed translation.",
            meeting_id,
        )
