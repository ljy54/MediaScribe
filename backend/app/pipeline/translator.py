from __future__ import annotations

import json
import logging
import re
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from pydantic import BaseModel, Field, ValidationError, model_validator

from ..config import settings
from ..db.jobs import GlossaryTerm
from ..providers.llm import LLMError, LLMProvider
from ..services.glossaries import _term_pattern, match_glossary_terms, normalize_term, verify_glossary_hits
from .segmenter import wrap_subtitle_lines

LOGGER = logging.getLogger(__name__)
TRANSLATION_PROMPT_VERSION = "v4"
GLOSSARY_PLACEHOLDER = re.compile(r"\bMSTERM\d+\b", re.IGNORECASE)


def compute_source_fingerprint(text: str) -> str:
    return sha256(text.strip().encode("utf-8")).hexdigest()


def compute_glossary_snapshot_digest(
    glossary_id: str | None,
    glossary_version: int,
    terms: list[GlossaryTerm] | None = None,
) -> str:
    term_items = [
        f"{t.normalized_source}\t{t.source_term}\t{t.target_term}\t{t.priority}\t{int(bool(t.case_sensitive))}"
        for t in sorted(
            terms or [],
            key=lambda item: (item.normalized_source, item.target_term, item.priority),
        )
    ]
    raw = "\n".join([glossary_id or "none", str(glossary_version), *term_items])
    return sha256(raw.encode("utf-8")).hexdigest()


def compute_context_digest(
    prev_text: str | None = None,
    next_text: str | None = None,
    summary_context: str | None = None,
) -> str:
    summary_snippet = (summary_context or "").strip()[:800]
    raw = "\0".join(
        [
            (prev_text or "").strip(),
            (next_text or "").strip(),
            summary_snippet,
        ]
    )
    return sha256(raw.encode("utf-8")).hexdigest()


class TranslationLLMOutput(BaseModel):
    translation: str = Field(min_length=1)

    @model_validator(mode="after")
    def non_blank(self) -> TranslationLLMOutput:
        if not self.translation.strip():
            raise ValueError("Translation cannot be blank.")
        return self


@dataclass
class SegmentTranslationResult:
    segment_id: int
    target_lang: str
    translated_text: str
    lines: list[str]
    model: str
    cache_key: str
    cache_hit: bool
    status: str
    error_message: str | None
    matched_terms: list[GlossaryTerm]
    hit_count: int
    violation_count: int
    hit_details: list[dict]
    source_fingerprint: str = ""


def build_translation_cache_key(
    source_text: str,
    target_lang: str,
    model_name: str,
    glossary_id: str | None,
    glossary_version: int,
    *,
    cache_namespace: str = "",
    glossary_terms: list[GlossaryTerm] | None = None,
    glossary_digest: str | None = None,
    prev_text: str | None = None,
    next_text: str | None = None,
    summary_context: str | None = None,
    prompt_version: str = TRANSLATION_PROMPT_VERSION,
) -> str:
    resolved_glossary_digest = glossary_digest or compute_glossary_snapshot_digest(
        glossary_id, glossary_version, glossary_terms
    )
    context_digest = compute_context_digest(prev_text, next_text, summary_context)
    raw = "\0".join(
        [
            cache_namespace,
            source_text.strip(),
            target_lang.strip().lower(),
            model_name.strip(),
            resolved_glossary_digest,
            context_digest,
            prompt_version,
        ]
    )
    return sha256(raw.encode("utf-8")).hexdigest()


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


def _parse_translation_json(raw: str) -> str:
    payload_str = _extract_json_object(raw)
    data = json.loads(payload_str)
    if isinstance(data, dict) and "translation" not in data and "translated_text" in data:
        data["translation"] = data["translated_text"]
    parsed = TranslationLLMOutput.model_validate(data)
    return parsed.translation.strip()


def _protect_glossary_terms(source: str, terms: list[GlossaryTerm]) -> tuple[str, dict[str, tuple[str, int]]] | None:
    text = normalize_term(source, case_sensitive=True)
    if GLOSSARY_PLACEHOLDER.search(text):
        return None
    vocabulary = {}
    for index, term in enumerate(terms, start=1):
        token = f"MSTERM{index:02d}"
        pattern = _term_pattern(term.source_term, case_sensitive=term.case_sensitive)
        text, occurrences = pattern.subn(f" {token} ", text)
        if not occurrences:
            return None
        vocabulary[token] = (term.target_term, occurrences)
    return text, vocabulary


def _restore_glossary_terms(text: str, vocabulary: dict[str, tuple[str, int]]) -> str:
    actual = Counter(match.group().upper() for match in GLOSSARY_PLACEHOLDER.finditer(text))
    required = {token: count for token, (_, count) in vocabulary.items()}
    if actual != required:
        raise ValueError("Translation did not preserve the protected glossary vocabulary.")
    return GLOSSARY_PLACEHOLDER.sub(lambda match: vocabulary[match.group().upper()][0], text)


def translate_segment_with_context(
    *,
    segment_id: int,
    source_text: str,
    prev_text: str | None,
    next_text: str | None,
    summary_context: str | None,
    target_lang: str,
    glossary_terms: list[GlossaryTerm],
    glossary_id: str | None,
    glossary_version: int,
    llm_provider: LLMProvider,
    model_name: str,
    cached_entry: tuple[str, list[str]] | None = None,
    max_retries: int | None = None,
    cache_namespace: str = "",
    glossary_digest: str | None = None,
    prompt_version: str = TRANSLATION_PROMPT_VERSION,
) -> SegmentTranslationResult:
    source_fp = compute_source_fingerprint(source_text)
    matched_terms = match_glossary_terms(source_text, glossary_terms)
    cache_key = build_translation_cache_key(
        source_text,
        target_lang,
        model_name,
        glossary_id,
        glossary_version,
        cache_namespace=cache_namespace,
        glossary_terms=glossary_terms,
        glossary_digest=glossary_digest,
        prev_text=prev_text,
        next_text=next_text,
        summary_context=summary_context,
        prompt_version=prompt_version,
    )

    if cached_entry is not None:
        cached_text, cached_lines = cached_entry
        hits, violations, details = verify_glossary_hits(matched_terms, cached_text)
        return SegmentTranslationResult(
            segment_id=segment_id,
            target_lang=target_lang,
            translated_text=cached_text,
            lines=cached_lines,
            model=model_name,
            cache_key=cache_key,
            cache_hit=True,
            status="DONE",
            error_message=None,
            matched_terms=matched_terms,
            hit_count=hits,
            violation_count=violations,
            hit_details=details,
            source_fingerprint=source_fp,
        )

    retries = settings.translation_max_retries if max_retries is None else max_retries
    term_lines = [
        f'- "{t.source_term}" -> "{t.target_term}"'
        + (f" ({t.notes})" if t.notes else "")
        for t in matched_terms
    ]
    glossary_block = (
        "Mandatory glossary terms (you MUST use these exact target translations):\n"
        + "\n".join(term_lines)
        if term_lines
        else "No glossary constraints for this line."
    )
    summary_snippet = (summary_context or "").strip()[:800] or "None provided."
    prompt = (
        f"Translate the CURRENT subtitle segment into target language '{target_lang}'.\n"
        "Preserve meaning, tone, and conciseness suitable for 1-2 line subtitles.\n"
        f"{glossary_block}\n\n"
        f"Meeting summary context:\n{summary_snippet}\n\n"
        f"Previous segment: {prev_text or '(start)'}\n"
        f"CURRENT segment to translate: {source_text}\n"
        f"Next segment: {next_text or '(end)'}\n\n"
        'Return ONLY a JSON object matching schema: {"translation": "..."}'
    )

    messages: list[dict[str, str]] = [{"role": "user", "content": prompt}]
    last_error: str | None = None
    best_candidate: str | None = None
    best_eval: tuple[int, int, list[dict]] | None = None
    protected_vocabulary: dict[str, tuple[str, int]] = {}

    for attempt in range(retries + 1):
        try:
            raw = llm_provider.chat(messages, max_tokens=1024)
            translated = _parse_translation_json(raw)
            if protected_vocabulary:
                translated = _restore_glossary_terms(translated, protected_vocabulary)
        except (LLMError, ValidationError, ValueError, json.JSONDecodeError) as exc:
            last_error = str(exc)
            if isinstance(exc, LLMError) and not exc.retryable:
                break
            if attempt < retries:
                messages = [
                    {"role": "user", "content": prompt},
                    {
                        "role": "user",
                        "content": 'Invalid JSON output. Return ONLY {"translation": "..."} with non-empty text.',
                    },
                ]
            continue

        hits, violations, details = verify_glossary_hits(matched_terms, translated)
        if best_candidate is None or (best_eval is not None and hits > best_eval[0]):
            best_candidate = translated
            best_eval = (hits, violations, details)

        if violations == 0:
            lines, _ = wrap_subtitle_lines(
                translated,
                cjk_line_chars=settings.subtitle_cjk_line_chars,
                latin_line_chars=settings.subtitle_latin_line_chars,
                max_lines=settings.subtitle_max_lines,
            )
            return SegmentTranslationResult(
                segment_id=segment_id,
                target_lang=target_lang,
                translated_text=translated,
                lines=lines,
                model=model_name,
                cache_key=cache_key,
                cache_hit=False,
                status="DONE",
                error_message=None,
                matched_terms=matched_terms,
                hit_count=hits,
                violation_count=0,
                hit_details=details,
                source_fingerprint=source_fp,
            )

        missing = [
            f'"{d["source_term"]}" -> "{d["expected_target"]}"'
            for d in details
            if not d["matched"]
        ]
        last_error = f"Glossary violation: missing {', '.join(missing)}"
        if attempt + 1 == retries and (protected := _protect_glossary_terms(source_text, matched_terms)):
            protected_source, protected_vocabulary = protected
            translations = {token: target for token, (target, _) in protected_vocabulary.items()}
            messages = [{
                "role": "user",
                "content": (
                    f"Translate the following subtitle into target language '{target_lang}' as a concise line. "
                    "Keep each protected term token unchanged wherever it occurs. Use natural grammar around the "
                    "tokens as if the listed target phrases had already been inserted.\n"
                    f"Protected vocabulary: {json.dumps(translations, ensure_ascii=False)}\n"
                    f"CURRENT segment to translate: {protected_source}\n"
                    'Return only a JSON object {"translation":"..."}.'
                ),
            }]
            continue
        if attempt < retries:
            messages = [
                {"role": "user", "content": prompt},
                {
                    "role": "assistant",
                    "content": json.dumps({"translation": translated}, ensure_ascii=False),
                },
                {
                    "role": "user",
                    "content": (
                        f"Your translation missed mandatory glossary term(s): {', '.join(missing)}. "
                        'Revise it to use the exact required target translation(s) and return ONLY {"translation": "..."}.'
                    ),
                },
            ]

    if best_candidate is not None and best_eval is not None:
        hits, violations, details = best_eval
        lines, _ = wrap_subtitle_lines(
            best_candidate,
            cjk_line_chars=settings.subtitle_cjk_line_chars,
            latin_line_chars=settings.subtitle_latin_line_chars,
            max_lines=settings.subtitle_max_lines,
        )
        return SegmentTranslationResult(
            segment_id=segment_id,
            target_lang=target_lang,
            translated_text=best_candidate,
            lines=lines,
            model=model_name,
            cache_key=cache_key,
            cache_hit=False,
            status="DONE",
            error_message=None,
            matched_terms=matched_terms,
            hit_count=hits,
            violation_count=violations,
            hit_details=details,
            source_fingerprint=source_fp,
        )

    return SegmentTranslationResult(
        segment_id=segment_id,
        target_lang=target_lang,
        translated_text="",
        lines=[],
        model=model_name,
        cache_key=cache_key,
        cache_hit=False,
        status="FAILED",
        error_message=last_error or "Translation failed.",
        matched_terms=matched_terms,
        hit_count=0,
        violation_count=len(matched_terms),
        hit_details=[
            {
                "term_id": t.id,
                "source_term": t.source_term,
                "expected_target": t.target_term,
                "matched": False,
            }
            for t in matched_terms
        ],
        source_fingerprint=source_fp,
    )


def summarize_translation_results(
    results: list[SegmentTranslationResult],
) -> dict[str, Any]:
    total = len(results)
    failed = sum(1 for r in results if r.status != "DONE")
    cache_hits = sum(1 for r in results if r.cache_hit)
    expected_terms = sum(len(r.matched_terms) for r in results)
    hit_terms = sum(r.hit_count for r in results)
    violations = sum(r.violation_count for r in results)
    consistency_rate = round(hit_terms / expected_terms, 4) if expected_terms else 1.0
    failure_rate = round(failed / total, 4) if total else 0.0
    return {
        "total": total,
        "translated": total - failed,
        "failed": failed,
        "failure_rate": failure_rate,
        "cache_hits": cache_hits,
        "expected_terms": expected_terms,
        "hit_terms": hit_terms,
        "violations": violations,
        "consistency_rate": consistency_rate,
    }
