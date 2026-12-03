from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from ..config import settings
from ..db.jobs import TranscriptSegment
from ..providers.llm import LLMError, LLMProvider
from ..services.glossaries import _term_pattern, normalize_term
from ..services.summaries import transcript_too_brief

LOGGER = logging.getLogger(__name__)

LATIN_TARGET_LANGS = {
    "en",
    "fr",
    "de",
    "es",
    "it",
    "pt",
    "nl",
    "pl",
    "cs",
    "sv",
    "da",
    "no",
    "fi",
    "ro",
    "hu",
    "tr",
    "vi",
    "id",
}
_CJK_RE = re.compile(r"[\u3400-\u9fff]")


class RawCandidateTerm(BaseModel):
    source_term: str = ""
    target_term: str = ""
    target_lang: str | None = None
    segment_ids: list[int] = Field(default_factory=list)
    source_excerpt: str | None = None
    case_sensitive: bool = False
    notes: str | None = None


class ChunkExtractionOutput(BaseModel):
    topic_summary: str = ""
    key_points: list[str] = Field(default_factory=list)
    terms: list[RawCandidateTerm] = Field(default_factory=list)


class MergedSummaryOutput(BaseModel):
    topic_summary: str = ""


@dataclass
class TopicAndTermsExtraction:
    topic_summary: str
    summary_degraded: bool
    degradation_reason: str | None
    chunk_count: int
    model: str
    raw_candidates: list[dict] = field(default_factory=list)


def _extract_json_object(raw: str) -> str:
    stripped = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", stripped)
    if fence:
        return fence.group(1).strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end != -1 and end > start:
        return stripped[start : end + 1]
    return stripped


def build_fallback_source_context(
    segments: list[TranscriptSegment], *, max_chars: int = 800
) -> str:
    if not segments:
        return ""
    if len(segments) <= 8:
        chosen = segments
    else:
        mid = len(segments) // 2
        indices = sorted(
            {0, 1, 2, max(0, mid - 1), mid, min(len(segments) - 1, mid + 1), len(segments) - 2, len(segments) - 1}
        )
        chosen = [segments[i] for i in indices]
    joined = " ".join(seg.text.strip() for seg in chosen if seg.text.strip())
    return joined[:max_chars].strip()


def partition_segments_for_topic(
    segments: list[TranscriptSegment],
    *,
    max_chars: int | None = None,
    max_segments: int | None = None,
) -> list[list[TranscriptSegment]]:
    char_limit = max_chars or settings.topic_chunk_max_chars
    seg_limit = max_segments or settings.topic_chunk_max_segments
    chunks: list[list[TranscriptSegment]] = []
    current: list[TranscriptSegment] = []
    current_chars = 0

    for seg in segments:
        line_len = len(seg.text) + 16
        if current and (
            len(current) >= seg_limit or current_chars + line_len > char_limit
        ):
            chunks.append(current)
            current = []
            current_chars = 0
        current.append(seg)
        current_chars += line_len

    if current:
        chunks.append(current)
    return chunks


def _parse_chunk_json(raw: str) -> ChunkExtractionOutput:
    payload = json.loads(_extract_json_object(raw))
    if not isinstance(payload, dict):
        raise TypeError("Expected JSON object from topic extraction.")
    if "summary" in payload and "topic_summary" not in payload:
        payload["topic_summary"] = payload["summary"]
    if "candidates" in payload and "terms" not in payload:
        payload["terms"] = payload["candidates"]
    return ChunkExtractionOutput.model_validate(payload)


def _build_chunk_prompt(
    chunk: list[TranscriptSegment],
    *,
    chunk_index: int,
    total_chunks: int,
    source_lang: str | None,
    target_langs: list[str],
    extract_candidates: bool,
) -> str:
    lines = "\n".join(
        f"[seg_id={seg.id}] {seg.text.strip()}"
        for seg in chunk
        if seg.id is not None and seg.text.strip()
    )
    langs_str = ", ".join(target_langs) if target_langs else "en"
    src_hint = source_lang or "auto"
    if extract_candidates:
        schema_desc = (
            '{\n'
            '  "topic_summary": "Concise 2-4 sentence summary covering main theme, domain context, proper nouns, and abbreviations",\n'
            '  "key_points": ["bullet key point / proper noun / acronym"],\n'
            '  "terms": [\n'
            '    {\n'
            '      "source_term": "exact term verbatim from source",\n'
            f'      "target_term": "recommended translation",\n'
            f'      "target_lang": "{target_langs[0] if target_langs else "en"}",\n'
            '      "segment_ids": [1],\n'
            '      "source_excerpt": "short verbatim quote",\n'
            '      "case_sensitive": false,\n'
            '      "notes": "proper noun / abbreviation / domain term"\n'
            '    }\n'
            '  ]\n'
            '}'
        )
        term_instr = (
            f"Extract domain-specific proper nouns, product/person names, acronyms, and recurring technical terms "
            f"with consistent suggested translations for target language(s): {langs_str}. "
            "Every source_term MUST appear verbatim in the provided segments."
        )
    else:
        schema_desc = (
            '{\n'
            '  "topic_summary": "Concise 2-4 sentence summary covering main theme, domain context, proper nouns, and abbreviations",\n'
            '  "key_points": ["key theme / proper noun / acronym"]\n'
            '}'
        )
        term_instr = "Focus on main topic, domain terminology, proper nouns, and abbreviations to guide subtitle translation."

    return (
        f"Analyze transcript chunk {chunk_index + 1} of {total_chunks} (source language: {src_hint}; target language(s): {langs_str}).\n"
        f"{term_instr}\n\n"
        f"Transcript segments:\n{lines}\n\n"
        f"Return ONLY valid JSON matching:\n{schema_desc}"
    )


def extract_topic_and_candidates(
    segments: list[TranscriptSegment],
    *,
    source_lang: str | None,
    target_langs: list[str],
    extract_candidates: bool,
    llm_provider: LLMProvider,
    model_name: str,
    max_chars: int | None = None,
    max_segments: int | None = None,
    lease_check: Callable[[], None] | None = None,
) -> TopicAndTermsExtraction:
    clean_targets = [lang.strip().lower() for lang in target_langs if lang.strip()]
    full_text = " ".join(seg.text.strip() for seg in segments if seg.text.strip())
    if not full_text:
        return TopicAndTermsExtraction(
            topic_summary="",
            summary_degraded=False,
            degradation_reason=None,
            chunk_count=0,
            model=model_name,
            raw_candidates=[],
        )

    # Ultra-brief transcripts in automatic mode fit directly into context without an extra LLM round-trip.
    if not extract_candidates and transcript_too_brief(full_text):
        return TopicAndTermsExtraction(
            topic_summary=full_text[:800],
            summary_degraded=False,
            degradation_reason=None,
            chunk_count=1,
            model="direct-short-context",
            raw_candidates=[],
        )

    chunks = partition_segments_for_topic(
        segments, max_chars=max_chars, max_segments=max_segments
    )
    chunk_summaries: list[str] = []
    all_key_points: list[str] = []
    collected_terms: list[dict] = []

    try:
        for idx, chunk in enumerate(chunks):
            if lease_check is not None:
                lease_check()
            prompt = _build_chunk_prompt(
                chunk,
                chunk_index=idx,
                total_chunks=len(chunks),
                source_lang=source_lang,
                target_langs=clean_targets,
                extract_candidates=extract_candidates,
            )
            raw = llm_provider.chat(
                [{"role": "user", "content": prompt}],
                max_tokens=1536 if extract_candidates else 512,
            )
            parsed = _parse_chunk_json(raw)
            summary_part = parsed.topic_summary.strip()
            if summary_part:
                chunk_summaries.append(summary_part)
            for kp in parsed.key_points:
                if kp.strip():
                    all_key_points.append(kp.strip())
            if extract_candidates:
                for t in parsed.terms:
                    collected_terms.append(t.model_dump())

        if not chunk_summaries and not all_key_points:
            raise ValueError("LLM returned empty topic summary.")

        if len(chunks) == 1:
            final_summary = (
                chunk_summaries[0]
                if chunk_summaries
                else "; ".join(all_key_points)
            )[:800].strip()
            return TopicAndTermsExtraction(
                topic_summary=final_summary,
                summary_degraded=False,
                degradation_reason=None,
                chunk_count=1,
                model=model_name,
                raw_candidates=collected_terms,
            )

        # Multi-chunk video: merge chunk summaries and proper nouns/abbreviations.
        if lease_check is not None:
            lease_check()
        merge_input = "\n".join(
            f"- Chunk {i + 1}: {text}" for i, text in enumerate(chunk_summaries)
        )
        kp_block = (
            "\nKey proper nouns & abbreviations:\n- " + "\n- ".join(all_key_points[:30])
            if all_key_points
            else ""
        )
        merge_prompt = (
            "Synthesize the following chunk notes from a long video into ONE concise topic context "
            "(3-5 sentences, <= 600 chars) to guide subtitle translation. "
            "Prioritize overall theme, domain, proper nouns, and abbreviations.\n\n"
            f"{merge_input}{kp_block}\n\n"
            'Return ONLY valid JSON: {"topic_summary": "..."}'
        )
        try:
            merged_raw = llm_provider.chat(
                [{"role": "user", "content": merge_prompt}],
                max_tokens=512,
            )
            merged_data = json.loads(_extract_json_object(merged_raw))
            merged_parsed = MergedSummaryOutput.model_validate(merged_data)
            final_summary = merged_parsed.topic_summary.strip()[:800]
            if not final_summary:
                raise ValueError("Empty merged topic_summary.")
            return TopicAndTermsExtraction(
                topic_summary=final_summary,
                summary_degraded=False,
                degradation_reason=None,
                chunk_count=len(chunks),
                model=model_name,
                raw_candidates=collected_terms,
            )
        except (LLMError, ValueError, json.JSONDecodeError) as merge_exc:
            LOGGER.warning(
                "Topic merge step degraded to concatenated chunk summaries: %s",
                merge_exc,
            )
            fallback_merged = " ".join(chunk_summaries)[:800].strip()
            return TopicAndTermsExtraction(
                topic_summary=fallback_merged,
                summary_degraded=True,
                degradation_reason=f"merge_fallback: {merge_exc}"[:240],
                chunk_count=len(chunks),
                model=model_name,
                raw_candidates=collected_terms,
            )

    except (LLMError, TypeError, ValueError, json.JSONDecodeError) as exc:
        LOGGER.warning("Pre-translation topic extraction failed, falling back: %s", exc)
        fallback = build_fallback_source_context(segments)
        return TopicAndTermsExtraction(
            topic_summary=fallback,
            summary_degraded=True,
            degradation_reason=str(exc)[:240],
            chunk_count=max(1, len(chunks)),
            model=model_name,
            raw_candidates=[],
        )


def check_target_lang_sanity(
    source_term: str,
    target_term: str,
    source_lang: str | None,
    target_lang: str,
) -> str | None:
    tgt_lang = target_lang.strip().lower()
    src_lang = (source_lang or "").strip().lower()
    base_tgt = tgt_lang.split("-", 1)[0]
    if base_tgt in LATIN_TARGET_LANGS and _CJK_RE.search(target_term):
        return f"Target term '{target_term}' contains CJK characters for target language '{tgt_lang}'."
    if (
        base_tgt == "zh"
        and src_lang not in ("zh", "zh-cn", "zh-tw")
        and _CJK_RE.search(source_term)
        and not _CJK_RE.search(target_term)
    ):
        return f"Target term '{target_term}' may not match Chinese target language '{tgt_lang}'."
    return None


def ground_term_in_segments(
    source_term: str,
    segments: list[TranscriptSegment],
    *,
    case_sensitive: bool = False,
) -> tuple[list[int], list[int], str | None]:
    clean = unicodedata.normalize("NFKC", source_term).strip()
    if not clean:
        return [], [], None
    pattern = _term_pattern(clean, case_sensitive=case_sensitive)
    matched_ids: list[int] = []
    matched_positions: list[int] = []
    first_excerpt: str | None = None

    for seg in segments:
        haystack = normalize_term(seg.text, case_sensitive=case_sensitive)
        if pattern.search(haystack):
            if seg.id is not None:
                matched_ids.append(seg.id)
            matched_positions.append(seg.position)
            if first_excerpt is None:
                first_excerpt = seg.text.strip()[:160]
    return matched_ids, matched_positions, first_excerpt
