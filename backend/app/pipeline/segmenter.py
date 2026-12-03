import json
import logging
import re
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator

from ..providers.llm import LLMError, LLMProvider

LOGGER = logging.getLogger(__name__)

STRONG_END_PUNCT = set("。！？!?…")
WEAK_CLAUSE_PUNCT = set("，,；;：:、—")
ALL_PUNCT = STRONG_END_PUNCT | WEAK_CLAUSE_PUNCT | set(".．\"'”’）)]】》")


@dataclass(frozen=True)
class WordToken:
    text: str
    start_ms: int
    end_ms: int
    speaker_id: int | None = None
    probability: float | None = None
    anchored: bool = True


@dataclass
class CueDraft:
    tokens: list[WordToken]
    speaker_id: int | None
    text: str
    start_ms: int
    end_ms: int
    timing_overflow: bool = False


class LLMSegmentItem(BaseModel):
    index: int = Field(ge=0)
    text: str = Field(min_length=1)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def validate_span(self) -> "LLMSegmentItem":
        if not self.text.strip():
            raise ValueError("Segment text cannot be blank.")
        if self.end_ms <= self.start_ms:
            raise ValueError("Segment end_ms must exceed start_ms.")
        return self


_LLM_OUTPUT_ADAPTER = TypeAdapter(list[LLMSegmentItem])


def is_cjk_or_fullwidth(ch: str) -> bool:
    code = ord(ch)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3000 <= code <= 0x303F
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
        or 0xFF00 <= code <= 0xFFEF
    )


def char_visual_width(
    ch: str, *, cjk_line_chars: int = 20, latin_line_chars: int = 42
) -> float:
    if is_cjk_or_fullwidth(ch):
        return latin_line_chars / cjk_line_chars
    return 1.0


def visual_width(
    text: str, *, cjk_line_chars: int = 20, latin_line_chars: int = 42
) -> float:
    return sum(
        char_visual_width(
            ch, cjk_line_chars=cjk_line_chars, latin_line_chars=latin_line_chars
        )
        for ch in text
    )


def join_tokens(tokens: list[WordToken]) -> str:
    parts: list[str] = []
    for token in tokens:
        raw = token.text
        if not raw or not raw.strip():
            continue
        if not parts:
            parts.append(raw.lstrip())
            continue
        parts.append(raw)
    return "".join(parts).strip()


def wrap_subtitle_lines(
    text: str,
    *,
    cjk_line_chars: int = 20,
    latin_line_chars: int = 42,
    max_lines: int = 2,
) -> tuple[list[str], bool]:
    clean = " ".join(text.strip().splitlines()).strip()
    if not clean:
        return [""], False
    line_limit = float(latin_line_chars) + 1e-6
    total_width = visual_width(
        clean, cjk_line_chars=cjk_line_chars, latin_line_chars=latin_line_chars
    )
    if total_width <= line_limit or max_lines <= 1:
        return [clean], total_width > line_limit * max_lines

    target = total_width / 2.0
    widths = [
        char_visual_width(
            ch, cjk_line_chars=cjk_line_chars, latin_line_chars=latin_line_chars
        )
        for ch in clean
    ]
    prefix = [0.0]
    for w in widths:
        prefix.append(prefix[-1] + w)

    best_idx: int | None = None
    best_score = float("inf")
    for idx in range(1, len(clean)):
        left_w = prefix[idx]
        right_w = total_width - left_w
        if left_w > line_limit or right_w > line_limit:
            continue
        ch_prev = clean[idx - 1]
        ch_curr = clean[idx]
        # Avoid breaking inside an ASCII word.
        if (
            ch_prev.isascii()
            and ch_prev.isalnum()
            and ch_curr.isascii()
            and ch_curr.isalnum()
        ):
            continue
        # Avoid starting line 2 with closing or trailing punctuation.
        if ch_curr in ALL_PUNCT:
            continue
        penalty = abs(left_w - target)
        if ch_curr.isspace():
            penalty -= 4.0
        elif ch_prev in WEAK_CLAUSE_PUNCT or ch_prev in STRONG_END_PUNCT:
            penalty -= 3.0
        if penalty < best_score:
            best_score = penalty
            best_idx = idx

    if best_idx is not None:
        line1 = clean[:best_idx].strip()
        line2 = clean[best_idx:].strip()
        if line1 and line2:
            return [line1, line2], False

    # Fallback: hard wrap greedily up to max_lines; flag overflow if it exceeds max_lines.
    lines: list[str] = []
    remaining = clean
    while remaining and len(lines) < max_lines:
        acc = 0.0
        cut = len(remaining)
        last_space = -1
        for idx, ch in enumerate(remaining):
            w = char_visual_width(
                ch, cjk_line_chars=cjk_line_chars, latin_line_chars=latin_line_chars
            )
            if ch.isspace():
                last_space = idx
            if acc + w > line_limit and idx > 0:
                cut = last_space if last_space > 0 else idx
                break
            acc += w
        if len(lines) == max_lines - 1:
            lines.append(remaining.strip())
            overflow = (
                visual_width(
                    remaining.strip(),
                    cjk_line_chars=cjk_line_chars,
                    latin_line_chars=latin_line_chars,
                )
                > line_limit
            )
            return lines, overflow
        lines.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    return [line for line in lines if line] or [clean], bool(remaining)


def _synthesize_tokens(
    text: str, start_ms: int, end_ms: int, speaker_id: int | None
) -> list[WordToken]:
    clean = text.strip()
    if not clean or end_ms <= start_ms:
        return []
    # Keep CJK chars as individual units and ASCII runs as word units.
    pieces = re.findall(r"\s*[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]|[^\S\r\n]*\S+", clean)
    if not pieces:
        pieces = [clean]
    weights = [max(1, len(piece.strip())) for piece in pieces]
    total_weight = sum(weights)
    span = end_ms - start_ms
    cursor = start_ms
    tokens: list[WordToken] = []
    acc_weight = 0
    for index, (piece, weight) in enumerate(zip(pieces, weights)):
        acc_weight += weight
        tok_end = (
            end_ms
            if index == len(pieces) - 1
            else max(cursor + 1, min(end_ms, start_ms + round(span * acc_weight / total_weight)))
        )
        tok_start = min(cursor, tok_end - 1)
        tokens.append(
            WordToken(
                text=piece,
                start_ms=tok_start,
                end_ms=tok_end,
                speaker_id=speaker_id,
                probability=None,
                anchored=False,
            )
        )
        cursor = tok_end
    return tokens


def build_token_stream(segments: list[dict[str, Any]]) -> list[WordToken]:
    stream: list[WordToken] = []
    last_end = 0
    for seg in segments:
        seg_start = max(last_end, int(seg["start_ms"]))
        seg_end = max(seg_start + 1, int(seg["end_ms"]))
        speaker_id = seg.get("speaker_id")
        raw_words = seg.get("words") or []
        seg_tokens: list[WordToken] = []
        cursor = seg_start
        for w in raw_words:
            w_text = str(w.get("text", ""))
            if not w_text.strip():
                continue
            w_start = max(cursor, min(seg_end - 1, int(w["start_ms"])))
            w_end = max(w_start + 1, min(seg_end, int(w["end_ms"])))
            prob = w.get("probability")
            seg_tokens.append(
                WordToken(
                    text=w_text,
                    start_ms=w_start,
                    end_ms=w_end,
                    speaker_id=speaker_id,
                    probability=float(prob) if prob is not None else None,
                    anchored=True,
                )
            )
            cursor = w_end
        if not seg_tokens:
            seg_tokens = _synthesize_tokens(
                str(seg.get("text", "")), seg_start, seg_end, speaker_id
            )
        else:
            full_compact = _compact(str(seg.get("text", "")))
            words_compact = _compact("".join(tok.text for tok in seg_tokens))
            if full_compact and full_compact != words_compact and full_compact.startswith(words_compact):
                # Preserve anchored prefix words and synthesize any trailing uncovered text.
                covered_len = len(words_compact)
                seen = 0
                split_pos = 0
                raw_text = str(seg.get("text", ""))
                for idx, ch in enumerate(raw_text):
                    if not ch.isspace():
                        seen += 1
                    if seen == covered_len:
                        split_pos = idx + 1
                        break
                remainder = raw_text[split_pos:].strip()
                if remainder:
                    tail_start = min(seg_end - 1, seg_tokens[-1].end_ms)
                    seg_tokens.extend(
                        _synthesize_tokens(remainder, tail_start, seg_end, speaker_id)
                    )
        stream.extend(seg_tokens)
        if seg_tokens:
            last_end = max(last_end, seg_tokens[-1].end_ms)
    return stream


def _ends_with_strong_punct(token_text: str) -> bool:
    stripped = token_text.rstrip()
    if not stripped:
        return False
    if stripped[-1] in STRONG_END_PUNCT:
        return True
    if stripped[-1] == ".":
        # Avoid splitting decimals like "3.14" or common short abbreviations like "Dr."
        return not (len(stripped) >= 2 and stripped[-2].isdigit())
    return False


def _ends_with_clause_punct(token_text: str) -> bool:
    stripped = token_text.rstrip()
    return bool(stripped) and stripped[-1] in WEAK_CLAUSE_PUNCT


def _draft_from_tokens(tokens: list[WordToken]) -> CueDraft:
    return CueDraft(
        tokens=list(tokens),
        speaker_id=tokens[0].speaker_id,
        text=join_tokens(tokens),
        start_ms=tokens[0].start_ms,
        end_ms=tokens[-1].end_ms,
    )


def rule_split_tokens(
    tokens: list[WordToken],
    *,
    pause_ms: int = 700,
    max_duration_ms: int = 8000,
    cjk_line_chars: int = 20,
    latin_line_chars: int = 42,
    max_lines: int = 2,
) -> list[CueDraft]:
    if not tokens:
        return []
    max_width = float(latin_line_chars * max_lines)
    one_line_width = float(latin_line_chars)

    cues: list[CueDraft] = []
    bucket: list[WordToken] = []

    def flush() -> None:
        nonlocal bucket
        if bucket:
            cues.append(_draft_from_tokens(bucket))
            bucket = []

    for token in tokens:
        if bucket:
            prev = bucket[-1]
            if token.speaker_id != prev.speaker_id or token.start_ms - prev.end_ms >= pause_ms:
                flush()
            else:
                candidate_text = join_tokens([*bucket, token])
                candidate_width = visual_width(
                    candidate_text,
                    cjk_line_chars=cjk_line_chars,
                    latin_line_chars=latin_line_chars,
                )
                candidate_duration = token.end_ms - bucket[0].start_ms
                if candidate_duration > max_duration_ms or candidate_width > max_width:
                    flush()

        bucket.append(token)
        curr_text = join_tokens(bucket)
        curr_width = visual_width(
            curr_text,
            cjk_line_chars=cjk_line_chars,
            latin_line_chars=latin_line_chars,
        )
        curr_duration = bucket[-1].end_ms - bucket[0].start_ms

        if _ends_with_strong_punct(token.text) or _ends_with_clause_punct(token.text) and (
            curr_duration >= 3200 or curr_width >= one_line_width * 0.85
        ):
            flush()

    flush()
    return cues


def _extract_json_payload(raw: str) -> str:
    stripped = raw.strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", stripped)
    if fence:
        return fence.group(1).strip()
    start = stripped.find("[")
    end = stripped.rfind("]")
    if start != -1 and end != -1 and end > start:
        return stripped[start : end + 1]
    return stripped


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _map_llm_items_to_cues(
    batch: list[CueDraft], items: list[LLMSegmentItem]
) -> list[CueDraft] | None:
    batch_tokens = [tok for cue in batch for tok in cue.tokens]
    char_to_token: list[int] = []
    batch_chars: list[str] = []
    for tok_idx, tok in enumerate(batch_tokens):
        for ch in tok.text:
            if not ch.isspace():
                batch_chars.append(ch)
                char_to_token.append(tok_idx)

    expected_compact = "".join(batch_chars)
    got_compact = "".join(_compact(item.text) for item in items)
    if not expected_compact or got_compact != expected_compact:
        return None

    mapped: list[CueDraft] = []
    cursor = 0
    for item in items:
        compact_item = _compact(item.text)
        length = len(compact_item)
        if length == 0:
            return None
        tok_indices = char_to_token[cursor : cursor + length]
        cursor += length
        first_tok = tok_indices[0]
        last_tok = tok_indices[-1]
        span_tokens = batch_tokens[first_tok : last_tok + 1]
        speakers = {tok.speaker_id for tok in span_tokens}
        if len(speakers) > 1:
            return None
        mapped.append(
            CueDraft(
                tokens=span_tokens,
                speaker_id=span_tokens[0].speaker_id,
                text=item.text.strip(),
                start_ms=span_tokens[0].start_ms,
                end_ms=span_tokens[-1].end_ms,
            )
        )
    return mapped


def refine_with_llm(
    cues: list[CueDraft],
    llm: LLMProvider,
    *,
    max_duration_ms: int = 8000,
    cjk_line_chars: int = 20,
    latin_line_chars: int = 42,
    max_lines: int = 2,
    batch_size: int = 30,
    max_retries: int = 2,
) -> tuple[list[CueDraft], bool]:
    if not cues:
        return cues, False

    refined: list[CueDraft] = []
    used_llm = False
    for start in range(0, len(cues), batch_size):
        batch = cues[start : start + batch_size]
        payload = [
            {
                "index": idx,
                "speaker_id": cue.speaker_id,
                "start_ms": cue.start_ms,
                "end_ms": cue.end_ms,
                "text": cue.text,
            }
            for idx, cue in enumerate(batch)
        ]
        prompt = (
            "You are a subtitle segmentation editor. Refine the following transcript segments by "
            "semantically merging overly fragmented clauses or splitting run-on sentences.\n"
            "Rules:\n"
            f"1. Keep each subtitle cue 1000-{max_duration_ms} ms and <= {max_lines} lines "
            f"(Chinese <= {cjk_line_chars} chars/line, English <= {latin_line_chars} chars/line).\n"
            "2. NEVER merge segments with different speaker_id values.\n"
            "3. Preserve the EXACT original characters and wording in sequence without adding, deleting, or paraphrasing words.\n"
            "4. Output ONLY a JSON array of objects matching this schema: "
            '[{"index": 0, "text": "...", "start_ms": 0, "end_ms": 1500}].\n\n'
            f"Input segments:\n{json.dumps(payload, ensure_ascii=False)}"
        )

        batch_result: list[CueDraft] | None = None
        messages = [{"role": "user", "content": prompt}]
        for attempt in range(max_retries + 1):
            try:
                raw = llm.chat(messages, max_tokens=4096)
                parsed = _LLM_OUTPUT_ADAPTER.validate_json(_extract_json_payload(raw))
                candidate = _map_llm_items_to_cues(batch, parsed)
                if candidate is not None:
                    batch_result = candidate
                    used_llm = True
                    break
                feedback = (
                    "Your output altered characters, crossed speaker boundaries, or did not match the input sequence. "
                    "Return ONLY valid JSON preserving every character verbatim."
                )
            except (LLMError, ValidationError, ValueError) as exc:
                if isinstance(exc, LLMError) and not exc.retryable:
                    LOGGER.warning("LLM segment refinement unavailable: %s", exc)
                    break
                feedback = f"Invalid JSON or schema ({type(exc).__name__}). Return ONLY a valid JSON array."
            if attempt < max_retries:
                messages = [
                    {"role": "user", "content": prompt},
                    {"role": "user", "content": feedback},
                ]
        refined.extend(batch_result if batch_result is not None else batch)

    return refined, used_llm


def _split_oversized_cue(
    cue: CueDraft,
    *,
    max_duration_ms: int,
    cjk_line_chars: int,
    latin_line_chars: int,
    max_lines: int,
) -> list[CueDraft]:
    max_width = float(latin_line_chars * max_lines)
    width = visual_width(
        cue.text, cjk_line_chars=cjk_line_chars, latin_line_chars=latin_line_chars
    )
    duration = cue.end_ms - cue.start_ms
    if (duration <= max_duration_ms and width <= max_width) or len(cue.tokens) <= 1:
        overflow = duration > max_duration_ms or width > max_width
        return [
            CueDraft(
                tokens=cue.tokens,
                speaker_id=cue.speaker_id,
                text=cue.text,
                start_ms=cue.start_ms,
                end_ms=cue.end_ms,
                timing_overflow=cue.timing_overflow or overflow,
            )
        ]

    # Choose the best split index near the middle, preferring punctuation or pauses.
    mid_ms = (cue.start_ms + cue.end_ms) / 2.0
    best_split = len(cue.tokens) // 2
    best_score = float("inf")
    for idx in range(1, len(cue.tokens)):
        prev_tok = cue.tokens[idx - 1]
        next_tok = cue.tokens[idx]
        left_text = join_tokens(cue.tokens[:idx])
        right_text = join_tokens(cue.tokens[idx:])
        left_w = visual_width(
            left_text, cjk_line_chars=cjk_line_chars, latin_line_chars=latin_line_chars
        )
        right_w = visual_width(
            right_text, cjk_line_chars=cjk_line_chars, latin_line_chars=latin_line_chars
        )
        score = abs(prev_tok.end_ms - mid_ms) / 100.0 + abs(left_w - right_w) * 0.25
        gap = max(0, next_tok.start_ms - prev_tok.end_ms)
        score -= min(gap, 1000) / 50.0
        if _ends_with_strong_punct(prev_tok.text):
            score -= 20.0
        elif _ends_with_clause_punct(prev_tok.text):
            score -= 10.0
        if score < best_score:
            best_score = score
            best_split = idx

    left_cue = _draft_from_tokens(cue.tokens[:best_split])
    right_cue = _draft_from_tokens(cue.tokens[best_split:])
    return _split_oversized_cue(
        left_cue,
        max_duration_ms=max_duration_ms,
        cjk_line_chars=cjk_line_chars,
        latin_line_chars=latin_line_chars,
        max_lines=max_lines,
    ) + _split_oversized_cue(
        right_cue,
        max_duration_ms=max_duration_ms,
        cjk_line_chars=cjk_line_chars,
        latin_line_chars=latin_line_chars,
        max_lines=max_lines,
    )


def align_and_constrain_cues(
    cues: list[CueDraft],
    *,
    media_duration_ms: int,
    min_duration_ms: int = 1000,
    max_duration_ms: int = 8000,
    cjk_line_chars: int = 20,
    latin_line_chars: int = 42,
    max_lines: int = 2,
) -> list[dict[str, Any]]:
    if not cues:
        return []
    max_width = float(latin_line_chars * max_lines)

    # 1. Word-boundary snap + split oversized cues.
    split_cues: list[CueDraft] = []
    for cue in cues:
        if not cue.tokens:
            continue
        snapped = CueDraft(
            tokens=cue.tokens,
            speaker_id=cue.speaker_id,
            text=cue.text or join_tokens(cue.tokens),
            start_ms=cue.tokens[0].start_ms,
            end_ms=cue.tokens[-1].end_ms,
            timing_overflow=cue.timing_overflow,
        )
        split_cues.extend(
            _split_oversized_cue(
                snapped,
                max_duration_ms=max_duration_ms,
                cjk_line_chars=cjk_line_chars,
                latin_line_chars=latin_line_chars,
                max_lines=max_lines,
            )
        )

    # 2. Merge ultra-short cues (< min_duration_ms) with adjacent same-speaker cues when safe.
    merged: list[CueDraft] = []
    idx = 0
    while idx < len(split_cues):
        curr = split_cues[idx]
        if curr.end_ms - curr.start_ms < min_duration_ms:
            if merged and merged[-1].speaker_id == curr.speaker_id:
                prev = merged[-1]
                combined_tokens = prev.tokens + curr.tokens
                combined_text = join_tokens(combined_tokens)
                combined_dur = curr.end_ms - prev.start_ms
                combined_w = visual_width(
                    combined_text,
                    cjk_line_chars=cjk_line_chars,
                    latin_line_chars=latin_line_chars,
                )
                if (
                    curr.start_ms - prev.end_ms <= 600
                    and combined_dur <= max_duration_ms
                    and combined_w <= max_width
                ):
                    merged[-1] = CueDraft(
                        tokens=combined_tokens,
                        speaker_id=prev.speaker_id,
                        text=combined_text,
                        start_ms=prev.start_ms,
                        end_ms=curr.end_ms,
                        timing_overflow=prev.timing_overflow or curr.timing_overflow,
                    )
                    idx += 1
                    continue
            if idx + 1 < len(split_cues) and split_cues[idx + 1].speaker_id == curr.speaker_id:
                nxt = split_cues[idx + 1]
                combined_tokens = curr.tokens + nxt.tokens
                combined_text = join_tokens(combined_tokens)
                combined_dur = nxt.end_ms - curr.start_ms
                combined_w = visual_width(
                    combined_text,
                    cjk_line_chars=cjk_line_chars,
                    latin_line_chars=latin_line_chars,
                )
                if (
                    nxt.start_ms - curr.end_ms <= 600
                    and combined_dur <= max_duration_ms
                    and combined_w <= max_width
                ):
                    merged.append(
                        CueDraft(
                            tokens=combined_tokens,
                            speaker_id=curr.speaker_id,
                            text=combined_text,
                            start_ms=curr.start_ms,
                            end_ms=nxt.end_ms,
                            timing_overflow=curr.timing_overflow or nxt.timing_overflow,
                        )
                    )
                    idx += 2
                    continue
        merged.append(curr)
        idx += 1

    # 3. Enforce monotonic non-overlapping bounds and extend/scale short cues into adjacent silence.
    timeline_cap = max(
        media_duration_ms,
        max((cue.end_ms for cue in merged), default=0),
    )
    for i, cue in enumerate(merged):
        prev_end = merged[i - 1].end_ms if i > 0 else 0
        next_start = merged[i + 1].start_ms if i + 1 < len(merged) else timeline_cap
        orig_start, orig_end = cue.start_ms, cue.end_ms
        start_ms = max(prev_end, min(orig_start, timeline_cap - 1))
        end_ms = max(start_ms + 1, min(orig_end, timeline_cap))

        if end_ms - start_ms < min_duration_ms:
            needed = min_duration_ms - (end_ms - start_ms)
            after_slack = max(0, next_start - end_ms)
            take_after = min(needed, after_slack)
            end_ms += take_after
            needed -= take_after
            if needed > 0:
                before_slack = max(0, start_ms - prev_end)
                take_before = min(needed, before_slack)
                start_ms -= take_before
                needed -= take_before
            if needed > 0:
                cue.timing_overflow = True

        if abs(start_ms - orig_start) > 500 or abs(end_ms - orig_end) > 1000:
            cue.timing_overflow = True
        if end_ms - start_ms > max_duration_ms or end_ms - start_ms < min_duration_ms:
            cue.timing_overflow = True

        cue.start_ms = start_ms
        cue.end_ms = end_ms

    # 4. Wrap subtitle lines & serialize segment rows.
    rows: list[dict[str, Any]] = []
    for cue in merged:
        lines, line_overflow = wrap_subtitle_lines(
            cue.text,
            cjk_line_chars=cjk_line_chars,
            latin_line_chars=latin_line_chars,
            max_lines=max_lines,
        )
        words = [
            {
                "start_ms": tok.start_ms,
                "end_ms": tok.end_ms,
                "text": tok.text,
                "probability": tok.probability,
                "anchored": tok.anchored,
            }
            for tok in cue.tokens
        ]
        rows.append(
            {
                "start_ms": cue.start_ms,
                "end_ms": cue.end_ms,
                "text": cue.text,
                "lines": lines,
                "words": words,
                "speaker_id": cue.speaker_id,
                "timing_overflow": cue.timing_overflow or line_overflow,
            }
        )
    return rows


def segment_transcript(
    raw_segments: list[dict[str, Any]],
    *,
    media_duration_ms: int,
    llm_provider: LLMProvider | None = None,
    pause_ms: int = 700,
    min_duration_ms: int = 1000,
    max_duration_ms: int = 8000,
    cjk_line_chars: int = 20,
    latin_line_chars: int = 42,
    max_lines: int = 2,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tokens = build_token_stream(raw_segments)
    if not tokens:
        return [], {"raw_segments": len(raw_segments), "segments": 0, "llm_refined": False, "overflow_count": 0}

    rule_cues = rule_split_tokens(
        tokens,
        pause_ms=pause_ms,
        max_duration_ms=max_duration_ms,
        cjk_line_chars=cjk_line_chars,
        latin_line_chars=latin_line_chars,
        max_lines=max_lines,
    )
    used_llm = False
    cues = rule_cues
    if llm_provider is not None:
        cues, used_llm = refine_with_llm(
            rule_cues,
            llm_provider,
            max_duration_ms=max_duration_ms,
            cjk_line_chars=cjk_line_chars,
            latin_line_chars=latin_line_chars,
            max_lines=max_lines,
        )

    rows = align_and_constrain_cues(
        cues,
        media_duration_ms=media_duration_ms,
        min_duration_ms=min_duration_ms,
        max_duration_ms=max_duration_ms,
        cjk_line_chars=cjk_line_chars,
        latin_line_chars=latin_line_chars,
        max_lines=max_lines,
    )
    metrics = {
        "raw_segments": len(raw_segments),
        "rule_cues": len(rule_cues),
        "segments": len(rows),
        "llm_refined": used_llm,
        "overflow_count": sum(1 for row in rows if row["timing_overflow"]),
    }
    return rows, metrics
