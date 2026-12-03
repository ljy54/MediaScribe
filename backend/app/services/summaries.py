import datetime as dt
import logging
import re

from langdetect import DetectorFactory, detect
from langdetect.lang_detect_exception import LangDetectException

from .. import prompts as P
from ..providers.llm import LLMError, get_llm_provider

LOGGER = logging.getLogger(__name__)
DetectorFactory.seed = 0


_SPEAKER_LINE = re.compile(r"^Speaker \d+:", re.MULTILINE)


TOO_BRIEF = "Recording is too brief to generate a meaningful summary."


def generate_title_for_meeting(summary: str, full_transcript: str) -> str:
    if not summary or summary.startswith("Error:") or summary == TOO_BRIEF:
        LOGGER.info("Summary is too short or an error, cannot generate title.")
        return ""
    try:
        title_prompt = f"""
Analyze the following meeting summary and the full transcript. Your task is to generate a short, dense, and meaningful title for the meeting.
**Instructions:**
1.  **Language:** The title MUST be in the same language as the summary.
2.  **Length:** Use 6 to 15 words, or up to 24 characters for Chinese.
3.  **Content:** The title should accurately reflect the main topics, decisions, or outcomes of the meeting. Avoid generic titles like "Meeting Summary" or "Project Update". It should be specific.
4.  **Format:** Output ONLY the title text, with no extra formatting, quotes, or preamble.
**Meeting Summary:**
---
{summary}
---

**Full Transcript (for context):**
---
{full_transcript[:2000]}
---

Based on the content, generate the title now.
"""
        generated_title = (
            get_llm_provider()
            .chat(
                [{"role": "user", "content": title_prompt}],
                max_tokens=256,
            )
            .strip('"')
        )
        return generated_title
    except Exception as e:
        LOGGER.error("Title generation failed: %s", e, exc_info=True)
        return ""


def detect_language_local(text_snippet: str) -> str:
    if not text_snippet:
        return "English"
    try:
        lang_code = detect(text_snippet)
        # Whisper can mix simplified and traditional Han characters. The
        # detector sometimes predicts Korean for those transcripts despite
        # the absence of Hangul, or Japanese despite the absence of kana.
        if lang_code not in ("zh-cn", "zh-tw") and not re.search(
            r"[\u3040-\u30ff\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]", text_snippet
        ):
            han_count = len(re.findall(r"[\u3400-\u9fff]", text_snippet))
            if han_count >= 5 and han_count * 2 >= sum(
                char.isalpha() for char in text_snippet
            ):
                lang_code = "zh-cn"
        LANG_MAP = {
            "ar": "Arabic",
            "cs": "Czech",
            "da": "Danish",
            "de": "German",
            "en": "English",
            "es": "Spanish",
            "fi": "Finnish",
            "fr": "French",
            "he": "Hebrew",
            "hi": "Hindi",
            "hu": "Hungarian",
            "id": "Indonesian",
            "it": "Italian",
            "ja": "Japanese",
            "ko": "Korean",
            "nl": "Dutch",
            "no": "Norwegian",
            "pl": "Polish",
            "pt": "Portuguese",
            "ro": "Romanian",
            "ru": "Russian",
            "sk": "Slovak",
            "sv": "Swedish",
            "sw": "Swahili",
            "th": "Thai",
            "tr": "Turkish",
            "vi": "Vietnamese",
            "zh-cn": "Chinese (Simplified)",
            "zh-tw": "Chinese (Traditional)",
        }
        language = LANG_MAP.get(lang_code, "English")
        LOGGER.info("Detected language via langdetect: %s (%s)", language, lang_code)
        return language
    except LangDetectException:
        LOGGER.warning("Langdetect failed for snippet, defaulting to English.")
        return "English"


def looks_diarized(transcript: str) -> bool:
    """True if the transcript carries speaker labels.

    Derived from the text itself so regenerating a summary from a stored
    transcript keeps the speaker guidance without extra bookkeeping.
    """
    return bool(transcript) and bool(_SPEAKER_LINE.search(transcript))


def build_summary_prompt(
    full_transcript: str,
    summary_length: str,
    summary_language_mode: str | None,
    summary_custom_language: str | None,
    context: str | None,
    meeting_date: str | None = None,
    duration_seconds: int | None = None,
) -> tuple[str, str, str]:
    """Assemble the prompt sent to the configured LLM.

    Split out of `summarise_transcript_in_worker` so the experimental
    on-device summariser can be handed byte-for-byte the same prompt (see
    GET /api/meetings/{mid}/summary-prompt). If the two ever drift, the
    cloud-vs-local comparison stops measuring the model and starts
    measuring the prompt.

    Returns (prompt, target_language, mode).
    """
    detected_language = detect_language_local(full_transcript[:2000])

    if summary_language_mode == "custom" and summary_custom_language:
        target_language = summary_custom_language
    elif summary_language_mode == "english":
        target_language = "English"
    else:
        target_language = detected_language

    context_section = ""
    if looks_diarized(full_transcript):
        # Kept in the instruction section rather than inside the transcript
        # block, so every summary template picks it up unchanged.
        context_section += P.SPEAKER_NOTE
    if context and context.strip():
        # `+=` not `=`: a plain assignment here discarded the speaker note
        # whenever the user had supplied context.
        context_section += f"""
<user_provided_context>
Critical context from the user — use as source of truth for names, projects, and technical terms.
---
{context}
---
</user_provided_context>
"""

    # Map legacy / unknown modes to narrative
    mode = (
        summary_length
        if summary_length in ("briefing", "essence", "recap", "narrative", "minutes")
        else "narrative"
    )

    date_str = meeting_date or dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
    duration_str = f"~{duration_seconds // 60} min" if duration_seconds else "unknown"

    template_map = {
        "briefing": P.BRIEFING,
        "essence": P.ESSENCE,
        "recap": P.RECAP,
        "narrative": P.NARRATIVE,
        "minutes": P.MINUTES,
    }
    prompt = template_map[mode].format(
        target_language=target_language,
        context_section=context_section,
        full_transcript=full_transcript,
        date=date_str,
        duration=duration_str,
    )

    # Restate the target language after the transcript. The instruction at
    # the top of the template is a long way from where generation starts,
    # and has been observed to drift (a German transcript summarised in
    # Polish). This also covers the briefing template, which never
    # interpolated {target_language} at all.
    prompt += (
        f"\n\n---\n\nWrite the entire summary in {target_language}, "
        "regardless of the language of the transcript. Quotations may stay "
        "in their original language."
    )
    return prompt, target_language, mode


def transcript_too_brief(full_transcript: str) -> bool:
    # Whisper returns Chinese, Japanese and Korean without word separators.
    if not full_transcript:
        return True
    other_text, cjk_count = re.subn(
        r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", " ", full_transcript
    )
    return cjk_count + len(other_text.split()) < 25


def summarise_transcript_in_worker(
    full_transcript: str,
    summary_length: str,
    summary_language_mode: str | None,
    summary_custom_language: str | None,
    context: str | None,
    meeting_date: str | None = None,
    duration_seconds: int | None = None,
) -> str:
    if transcript_too_brief(full_transcript):
        return TOO_BRIEF
    try:
        prompt, _target_language, _mode = build_summary_prompt(
            full_transcript,
            summary_length,
            summary_language_mode,
            summary_custom_language,
            context,
            meeting_date,
            duration_seconds,
        )
        return get_llm_provider().chat(
            [{"role": "user", "content": prompt}],
            max_tokens=8192,
        )
    except LLMError as exc:
        LOGGER.warning("Summary generation failed: %s", exc)
        return f"Error: {exc}"
    except Exception as e:
        LOGGER.error("Summary generation failed: %s", e, exc_info=True)
        return "Error: Summary generation failed."


def resolve_target_language(
    language_mode: str | None,
    custom_language: str | None,
    text_for_detection: str | None,
) -> str:
    """Turn a language *mode* into an actual language name.

    'auto' and 'english' are UI modes, not languages: handing them to the
    translator verbatim asked the model to "translate into auto", which is
    what produced summaries reading "Error: Translation to auto failed."
    Mirrors the resolution `build_summary_prompt` already does, so switching
    language on a finished summary lands on the same language a fresh
    summary would have used.
    """
    if language_mode == "custom" and custom_language and custom_language.strip():
        return custom_language.strip()
    if language_mode == "english":
        return "English"
    return detect_language_local((text_for_detection or "")[:2000])


def translate_text(text: str, target_language: str, context: str | None) -> str:
    """Translate `text`, or raise — never return an error string.

    The caller writes the result straight back into `summary_markdown`, so a
    failure message returned here would replace the user's whole summary.
    """
    if not text or not text.strip():
        return text
    context_prompt = ""
    if context and context.strip():
        context_prompt = (
            f"Use this context for consistent terminology: <context>{context}</context>"
        )
    prompt = f"""Translate the following text into {target_language}.
Maintain original formatting (like markdown headers and lists).
{context_prompt}
Only return the translated text.

<text_to_translate>
{text}
</text_to_translate>"""
    return get_llm_provider().chat(
        [{"role": "user", "content": prompt}],
        max_tokens=8192,
    )
