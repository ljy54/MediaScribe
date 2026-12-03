import json
from html import escape
from typing import Any

from ..db.jobs import Job, TranscriptSegment, Translation
from ..pipeline.translator import compute_source_fingerprint


def _segment_translation_state(
    seg: TranscriptSegment, translation: Translation | None
) -> str:
    if translation is None:
        return "MISSING"
    if translation.status in ("FAILED", "STALE", "UNVERIFIED"):
        return translation.status
    if not translation.translated_text or not translation.translated_text.strip():
        return "MISSING"
    if translation.source_fingerprint is None:
        return "UNVERIFIED"
    if translation.source_fingerprint != compute_source_fingerprint(seg.text):
        return "STALE"
    return "DONE"


def format_srt_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def format_vtt_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def format_ass_timestamp(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    centis = millis // 10
    return f"{hours:d}:{minutes:02d}:{seconds:02d}.{centis:02d}"


def _target_lines_from_translation(translation: Translation | None) -> list[str]:
    if translation is None or not translation.translated_text.strip():
        return []
    return (
        [line for line in translation.lines if line.strip()]
        if translation.lines
        else []
    ) or [translation.translated_text.strip()]


def _cue_lines(
    seg: TranscriptSegment,
    *,
    translation: Translation | None = None,
    has_target_mode: bool = False,
    bilingual: bool = False,
    preview: bool = False,
) -> list[str]:
    source_lines = (
        [line for line in seg.lines if line.strip()] if seg.lines else []
    ) or [seg.text.strip()]
    if not has_target_mode:
        return source_lines

    state = _segment_translation_state(seg, translation)
    raw_target = _target_lines_from_translation(translation)
    if state == "DONE" and raw_target:
        return [*source_lines, *raw_target] if bilingual else raw_target

    if preview:
        if state == "STALE":
            marked = (
                [f"[译文已过期] {raw_target[0]}", *raw_target[1:]]
                if raw_target
                else ["[译文已过期]"]
            )
        elif state == "UNVERIFIED":
            marked = (
                [f"[待核验] {raw_target[0]}", *raw_target[1:]]
                if raw_target
                else ["[待核验]"]
            )
        else:
            marked = ["[缺失译文]"]
        return [*source_lines, *marked] if bilingual else marked

    return source_lines


def format_srt(
    segments: list[TranscriptSegment],
    speakers: dict[int, str],
    *,
    include_speakers: bool = False,
    translations: dict[int, Translation] | None = None,
    bilingual: bool = False,
    preview: bool = False,
) -> str:
    blocks: list[str] = []
    has_target = translations is not None
    for idx, seg in enumerate(segments, start=1):
        tr = translations.get(seg.id) if (translations is not None and seg.id is not None) else None
        lines = _cue_lines(
            seg,
            translation=tr,
            has_target_mode=has_target,
            bilingual=bilingual,
            preview=preview,
        )
        if include_speakers and seg.speaker_id and seg.speaker_id in speakers:
            lines = [f"[{speakers[seg.speaker_id]}] {lines[0]}", *lines[1:]]
        blocks.append(
            f"{idx}\n{format_srt_timestamp(seg.start_ms)} --> {format_srt_timestamp(seg.end_ms)}\n"
            + "\n".join(lines)
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def format_vtt(
    segments: list[TranscriptSegment],
    speakers: dict[int, str],
    *,
    include_speakers: bool = False,
    translations: dict[int, Translation] | None = None,
    bilingual: bool = False,
    preview: bool = False,
) -> str:
    blocks: list[str] = ["WEBVTT"]
    has_target = translations is not None
    for idx, seg in enumerate(segments, start=1):
        tr = translations.get(seg.id) if (translations is not None and seg.id is not None) else None
        lines = _cue_lines(
            seg,
            translation=tr,
            has_target_mode=has_target,
            bilingual=bilingual,
            preview=preview,
        )
        body = "\n".join(lines)
        if include_speakers and seg.speaker_id and seg.speaker_id in speakers:
            body = f"<v {speakers[seg.speaker_id]}>{body}"
        blocks.append(
            f"{idx}\n{format_vtt_timestamp(seg.start_ms)} --> {format_vtt_timestamp(seg.end_ms)}\n{body}"
        )
    return "\n\n".join(blocks) + "\n"


def _escape_ass(text: str) -> str:
    # Inline overrides and special control sequences are reserved for our layout.
    return " ".join(text.splitlines()).translate(str.maketrans({"\\": "＼", "{": "｛", "}": "｝"}))


def format_ass(
    segments: list[TranscriptSegment],
    speakers: dict[int, str],
    *,
    title: str = "MediaScribe Subtitles",
    include_speakers: bool = False,
    font_name: str = "Noto Sans CJK SC",
    font_size: int = 54,
    translations: dict[int, Translation] | None = None,
    bilingual: bool = False,
    preview: bool = False,
) -> str:
    header = "\n".join(
        [
            "[Script Info]",
            f"Title: {title}",
            "ScriptType: v4.00+",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "PlayResX: 1920",
            "PlayResY: 1080",
            "",
            "[V4+ Styles]",
            (
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                "Alignment, MarginL, MarginR, MarginV, Encoding"
            ),
            (
                f"Style: Default,{font_name},{font_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
                "0,0,0,0,100,100,0,0,1,2.5,1.0,2,40,40,48,1"
            ),
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )
    events: list[str] = []
    has_target = translations is not None
    for seg in segments:
        speaker_name = (
            speakers.get(seg.speaker_id, "")
            if seg.speaker_id is not None
            else ""
        )
        tr = translations.get(seg.id) if (translations is not None and seg.id is not None) else None
        lines = [
            _escape_ass(line)
            for line in _cue_lines(
                seg,
                translation=tr,
                has_target_mode=has_target,
                bilingual=bilingual,
                preview=preview,
            )
        ]
        if include_speakers and speaker_name:
            lines[0] = f"[{_escape_ass(speaker_name)}] {lines[0]}"
        dialogue_text = "\\N".join(lines)
        events.append(
            f"Dialogue: 0,{format_ass_timestamp(seg.start_ms)},{format_ass_timestamp(seg.end_ms)},"
            f"Default,,0,0,0,,{dialogue_text}"
        )
    return header + "\n" + ("\n".join(events) + "\n" if events else "")


def format_timeline(job_id, cues: list[dict], fmt: str, *, font_size: int = 54, target_only: bool = False) -> str:
    segments = []
    for position, cue in enumerate(cues):
        if not 0 <= cue["start_ms"] < cue["end_ms"]:
            continue
        lines = cue["target_lines"] if target_only else [*cue["source_lines"], *cue["target_lines"]]
        if fmt in {"vtt", "srt"}:
            lines = [escape(line, quote=False) for line in lines]
        segments.append(TranscriptSegment(
            job_id=job_id,
            position=position,
            start_ms=cue["start_ms"],
            end_ms=cue["end_ms"],
            text="",
            lines=lines,
        ))
    if fmt == "ass":
        return format_ass(segments, {}, font_size=font_size)
    if fmt == "srt":
        return format_srt(segments, {})
    return format_vtt(segments, {})


def format_txt(
    segments: list[TranscriptSegment],
    speakers: dict[int, str],
    *,
    include_speakers: bool = True,
    translations: dict[int, Translation] | None = None,
    bilingual: bool = False,
    preview: bool = False,
) -> str:
    lines: list[str] = []
    has_target = translations is not None
    for seg in segments:
        prefix = f"[{format_vtt_timestamp(seg.start_ms)}] "
        if include_speakers and seg.speaker_id and seg.speaker_id in speakers:
            prefix += f"{speakers[seg.speaker_id]}: "
        tr = translations.get(seg.id) if (translations is not None and seg.id is not None) else None
        state = _segment_translation_state(seg, tr) if has_target else "SOURCE"
        if has_target and state == "DONE" and tr is not None:
            if bilingual:
                lines.append(f"{prefix}{seg.text}\n{tr.translated_text}")
            else:
                lines.append(f"{prefix}{tr.translated_text}")
        elif has_target and preview:
            if state == "STALE" and tr is not None:
                tgt = f"[译文已过期] {tr.translated_text}"
            elif state == "UNVERIFIED" and tr is not None:
                tgt = f"[待核验] {tr.translated_text}"
            else:
                tgt = "[缺失译文]"
            lines.append(f"{prefix}{seg.text}\n{tgt}" if bilingual else f"{prefix}{tgt}")
        else:
            lines.append(f"{prefix}{seg.text}")
    return "\n".join(lines) + ("\n" if lines else "")


def format_json(
    job: Job,
    segments: list[TranscriptSegment],
    speakers: dict[int, str],
    *,
    translations: dict[int, Translation] | None = None,
    target_lang: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "job_id": str(job.id),
        "title": job.title,
        "language": job.language,
        "target_lang": target_lang,
        "speakers": [
            {"id": sp_id, "label": label} for sp_id, label in sorted(speakers.items())
        ],
        "segments": [
            {
                "id": seg.id,
                "stable_id": seg.stable_id,
                "source_version": seg.source_version,
                "position": seg.position,
                "start_ms": seg.start_ms,
                "end_ms": seg.end_ms,
                "text": seg.text,
                "lines": seg.lines,
                "translated_text": translations[seg.id].translated_text
                if (translations is not None and seg.id in translations)
                else None,
                "translated_lines": translations[seg.id].lines
                if (translations is not None and seg.id in translations)
                else None,
                "translation_status": _segment_translation_state(
                    seg, translations.get(seg.id)
                )
                if translations is not None
                else None,
                "speaker_id": seg.speaker_id,
                "speaker_label": speakers.get(seg.speaker_id)
                if seg.speaker_id is not None
                else None,
                "timing_overflow": seg.timing_overflow,
                "words": seg.words,
            }
            for seg in segments
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def format_markdown(
    job: Job,
    segments: list[TranscriptSegment],
    speakers: dict[int, str],
    *,
    title: str | None = None,
    summary_markdown: str | None = None,
    translations: dict[int, Translation] | None = None,
    bilingual: bool = False,
    preview: bool = False,
) -> str:
    parts = [f"# {title or job.title or 'MediaScribe Export'}"]
    if summary_markdown:
        parts.extend(["", "## Summary", "", summary_markdown.strip()])
    parts.extend(["", "## Transcript", ""])
    has_target = translations is not None
    for seg in segments:
        speaker = (
            f"**{speakers[seg.speaker_id]}** "
            if seg.speaker_id and seg.speaker_id in speakers
            else ""
        )
        tr = translations.get(seg.id) if (translations is not None and seg.id is not None) else None
        state = _segment_translation_state(seg, tr) if has_target else "SOURCE"
        if has_target and state == "DONE" and tr is not None:
            if bilingual:
                parts.append(
                    f"- `{format_vtt_timestamp(seg.start_ms)}` {speaker}{seg.text}  \n  {tr.translated_text}"
                )
            else:
                parts.append(
                    f"- `{format_vtt_timestamp(seg.start_ms)}` {speaker}{tr.translated_text}"
                )
        elif has_target and preview:
            if state == "STALE" and tr is not None:
                tgt = f"[译文已过期] {tr.translated_text}"
            elif state == "UNVERIFIED" and tr is not None:
                tgt = f"[待核验] {tr.translated_text}"
            else:
                tgt = "[缺失译文]"
            if bilingual:
                parts.append(
                    f"- `{format_vtt_timestamp(seg.start_ms)}` {speaker}{seg.text}  \n  {tgt}"
                )
            else:
                parts.append(f"- `{format_vtt_timestamp(seg.start_ms)}` {speaker}{tgt}")
        else:
            parts.append(f"- `{format_vtt_timestamp(seg.start_ms)}` {speaker}{seg.text}")
    return "\n".join(parts) + "\n"
