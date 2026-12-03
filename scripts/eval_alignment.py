"""Sample 20 subtitle sentences to evaluate word-boundary alignment error and export validity."""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.db.jobs import Job, TranscriptSegment
from app.pipeline.segmenter import segment_transcript, visual_width
from app.services.subtitles import format_ass, format_srt, format_vtt


def build_synthetic_fixture() -> tuple[list[dict[str, Any]], int]:
    """24 bilingual & multi-speaker sentences with deterministic word timestamps."""
    sentences = [
        (1, "大家好，欢迎参加今天的项目进度同步会。"),
        (1, "本周我们重点推进第二阶段字幕切分与时间轴对齐功能。"),
        (2, "我已经完成了规则分句和词级边界吸附的核心实现。"),
        (2, "目前单条字幕时长严格控制在两到六秒之间。"),
        (1, "中文每行不超过二十个字，英文不超过四十二个字符。"),
        (2, "是的，最多保留两行，并且绝不会跨越说话人边界。"),
        (1, "如果遇到极短的感叹词，系统会自动尝试向前后静音扩展。"),
        (2, "实在无法满足一秒最小时长时，会在界面上标出溢出提示。"),
        (1, "Let us also verify mixed English and Chinese subtitle wrapping."),
        (2, "Sure, MediaScribe handles both languages cleanly in SRT and VTT."),
        (1, "段落编辑器方面，现在支持文本微调和起止时间加减一百毫秒。"),
        (2, "用户还可以在任意字符位置拆分字幕，或者合并相邻片段。"),
        (1, "每次编辑都会记录快照，方便用户连续撤销并恢复历史版本。"),
        (2, "导出中心会保存文件并设置七天有效期，到期自动清理。"),
        (1, "另外我们增加了 ASS 字幕样式输出，兼容桌面播放器渲染。"),
        (2, "前端任务详情页可以直接播放音视频并实时预览当前字幕。"),
        (1, "点击任意段落的时间戳就能立即跳转到对应播放位置。"),
        (2, "说话人标签也支持在线重命名，并同步更新关联的会议纪要。"),
        (1, "接下来我们需要抽样检查二十句话的时间轴对齐误差。"),
        (2, "目标是将每句的起止对齐误差控制在五百毫秒以内。"),
        (1, "请确保导出的字幕文件能够被标准播放器正常解析和播放。"),
        (2, "好的，我这就运行抽样脚本并生成最终的评测基线报告。"),
        (1, "如果全部测试通过，我们就可以进入第三阶段的翻译与术语库开发。"),
        (2, "没问题，感谢各位的配合，今天的会议就到这里。"),
    ]
    raw_segments: list[dict[str, Any]] = []
    cursor_ms = 250
    for speaker_id, text in sentences:
        words: list[dict[str, Any]] = []
        seg_start = cursor_ms
        # Tokenize English words or individual Chinese chars with realistic timing.
        if text.isascii():
            parts = text.split()
            for idx, w in enumerate(parts):
                w_start = cursor_ms
                w_dur = max(160, len(w) * 65)
                w_end = w_start + w_dur
                words.append(
                    {
                        "start_ms": w_start,
                        "end_ms": w_end,
                        "text": (" " if idx > 0 else "") + w,
                        "probability": 0.96,
                    }
                )
                cursor_ms = w_end + 35
        else:
            for ch in text:
                w_start = cursor_ms
                w_dur = 85 if ch in "，。！？、" else 175
                w_end = w_start + w_dur
                words.append(
                    {
                        "start_ms": w_start,
                        "end_ms": w_end,
                        "text": ch,
                        "probability": 0.95,
                    }
                )
                cursor_ms = w_end + (120 if ch in "，。！？" else 15)
        seg_end = cursor_ms - 15
        raw_segments.append(
            {
                "start_ms": seg_start,
                "end_ms": seg_end,
                "speaker_id": speaker_id,
                "text": text,
                "words": words,
            }
        )
        cursor_ms += 450
    return raw_segments, cursor_ms + 500


def probe_subtitle_with_ffprobe(content: str, suffix: str) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return {"checked": False, "reason": "ffprobe_not_found"}
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=f".{suffix}", encoding="utf-8", delete=False
    ) as tmp:
        tmp.write(content)
        path = Path(tmp.name)
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,codec_name",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            return {"checked": True, "ok": False, "error": proc.stderr.strip()}
        data = json.loads(proc.stdout or "{}")
        streams = data.get("streams") or []
        return {
            "checked": True,
            "ok": any(s.get("codec_type") == "subtitle" for s in streams),
            "streams": streams,
        }
    finally:
        path.unlink(missing_ok=True)


def evaluate_segments(
    segments: list[dict[str, Any]], sample_size: int = 20
) -> dict[str, Any]:
    if not segments:
        raise RuntimeError("No segments available for alignment evaluation.")
    count = min(sample_size, len(segments))
    step = len(segments) / count
    sampled = [segments[int(i * step)] for i in range(count)]

    samples: list[dict[str, Any]] = []
    errors: list[int] = []
    violations = 0
    prev_end = -1
    for seg in segments:
        if seg["start_ms"] < prev_end or seg["start_ms"] >= seg["end_ms"]:
            violations += 1
        prev_end = seg["end_ms"]
        lines = seg.get("lines") or [seg["text"]]
        if len(lines) > 2 or any(visual_width(line) > 42.5 for line in lines):
            violations += 1

    for idx, seg in enumerate(sampled, start=1):
        words = seg.get("words") or []
        if words:
            word_start = int(words[0]["start_ms"])
            word_end = int(words[-1]["end_ms"])
        else:
            word_start = int(seg["start_ms"])
            word_end = int(seg["end_ms"])
        start_err = abs(int(seg["start_ms"]) - word_start)
        end_err = abs(int(seg["end_ms"]) - word_end)
        max_err = max(start_err, end_err)
        errors.append(max_err)
        samples.append(
            {
                "sample_index": idx,
                "text": seg["text"],
                "speaker_id": seg.get("speaker_id"),
                "start_ms": seg["start_ms"],
                "end_ms": seg["end_ms"],
                "word_start_ms": word_start,
                "word_end_ms": word_end,
                "start_err_ms": start_err,
                "end_err_ms": end_err,
                "max_err_ms": max_err,
                "timing_overflow": bool(seg.get("timing_overflow", False)),
            }
        )

    sorted_errors = sorted(errors)
    p95_idx = min(len(sorted_errors) - 1, max(0, int(0.95 * len(sorted_errors)) - 1))
    within_500 = sum(1 for e in errors if e <= 500)
    return {
        "total_segments": len(segments),
        "sample_count": len(samples),
        "mean_abs_error_ms": round(sum(errors) / len(errors), 2),
        "max_abs_error_ms": max(errors),
        "p95_abs_error_ms": sorted_errors[p95_idx],
        "within_500ms_count": within_500,
        "within_500ms_rate": round(within_500 / len(errors), 4),
        "constraint_violations": violations,
        "samples": samples,
    }


def fetch_job_segments(
    url: str, job_id: str, *, team_id: str | None, lang: str | None
) -> tuple[list[dict[str, Any]], dict[str, str], str | None]:
    token = os.getenv("MEDIASCRIBE_EVAL_ACCESS_TOKEN")
    cookies = {"ms_access": token} if token else None
    headers = {"X-Team-ID": team_id} if team_id else None
    with httpx.Client(base_url=url, timeout=30, cookies=cookies, headers=headers) as client:
        items: list[dict[str, Any]] = []
        version = None
        if lang:
            res = client.get(f"/api/v1/jobs/{job_id}/subtitle-quality", params={"lang": lang})
            res.raise_for_status()
            timeline = res.json()
            version = timeline["version"]
            items = [
                {**cue, "text": cue["source_text"], "lines": cue["source_lines"]}
                for cue in timeline["cues"]
            ]
        else:
            offset = 0
            while True:
                res = client.get(
                    f"/api/v1/jobs/{job_id}/segments", params={"offset": offset, "limit": 250}
                )
                res.raise_for_status()
                body = res.json()
                batch = body["items"]
                if not batch:
                    break
                items.extend(batch)
                offset += len(batch)
                if len(items) >= body["total"]:
                    break
        exports = {}
        params = {"lang": lang, "bilingual": "true", "inline": "true", "subtitle_version": version} if lang else {}
        for fmt in ("srt", "vtt", "ass"):
            exp = client.get(f"/api/v1/jobs/{job_id}/exports/{fmt}", params=params)
            exp.raise_for_status()
            exports[fmt] = exp.text
        return items, exports, version


def evaluate_reference(segments: list[dict], reference: list[dict], sample_count: int) -> dict:
    by_id = {(row.get("segment_id", row.get("id")), row.get("part", 0)): row for row in segments}
    manual_by_id = {(row["segment_id"], row.get("part", 0)): row for row in reference}
    if len(reference) != len(manual_by_id) or len(reference) < sample_count or sample_count < 1:
        raise ValueError("Provide distinct independently timed references for every requested sample.")
    if unexpected := manual_by_id.keys() - by_id.keys():
        raise ValueError(f"Reference contains cues from another subtitle version: {sorted(unexpected)}")
    errors, compared = [], []
    sample_keys = list(manual_by_id)
    for i in range(sample_count):
        key = sample_keys[i * len(reference) // sample_count]
        expected = manual_by_id[key]
        actual = by_id[key]
        start_ms, end_ms = expected.get("start_ms"), expected.get("end_ms")
        if type(start_ms) is not int or type(end_ms) is not int or not 0 <= start_ms < end_ms:
            raise ValueError(f"Fill in valid reference start_ms and end_ms for cue {key}")
        start_error = abs(actual["start_ms"] - start_ms)
        end_error = abs(actual["end_ms"] - end_ms)
        errors.extend((start_error, end_error))
        compared.append({
            "segment_id": key[0], "part": key[1],
            "start_err_ms": start_error, "end_err_ms": end_error,
        })
    return {
        "reference": "independent",
        "sample_count": len(compared),
        "mean_abs_error_ms": round(sum(errors) / len(errors), 2),
        "p95_abs_error_ms": sorted(errors)[math.ceil(0.95 * len(errors)) - 1],
        "max_abs_error_ms": max(errors),
        "constraint_violations": sum(bool(row.get("issues")) for row in segments),
        "blocking_violations": sum(bool(row.get("blocking")) for row in segments),
        "samples": compared,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-id", help="Evaluate an existing job from the running API.")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="API base URL.")
    parser.add_argument("--team-id", help="Evaluate in this workspace; set MEDIASCRIBE_EVAL_ACCESS_TOKEN for session authentication.")
    parser.add_argument("--lang", help="Target language for the bilingual QA timeline.")
    parser.add_argument("--reference", type=Path, help="JSON with manually measured cue IDs and times.")
    parser.add_argument("--samples", type=int, default=20, help="Number of sentences to sample.")
    parser.add_argument("--output", type=Path, help="Optional JSON report path.")
    args = parser.parse_args()

    if (args.reference or args.lang) and not args.job_id:
        parser.error("--reference and --lang require --job-id")
    version = None
    if args.job_id:
        segments, exports_map, version = fetch_job_segments(args.url, args.job_id, team_id=args.team_id, lang=args.lang)
    else:
        raw, duration_ms = build_synthetic_fixture()
        rows, _ = segment_transcript(raw, media_duration_ms=duration_ms, llm_provider=None)
        segments = rows
        speakers = {1: "Speaker 1", 2: "Speaker 2"}
        seg_models = [
            TranscriptSegment(
                job_id=Job(asset_id="00000000-0000-0000-0000-000000000000", type="TRANSCRIBE", idempotency_key="x").id,
                position=idx,
                start_ms=r["start_ms"],
                end_ms=r["end_ms"],
                text=r["text"],
                lines=r["lines"],
                words=r["words"],
                speaker_id=r["speaker_id"],
                timing_overflow=r["timing_overflow"],
            )
            for idx, r in enumerate(rows)
        ]
        exports_map = {
            "srt": format_srt(seg_models, speakers, include_speakers=True),
            "vtt": format_vtt(seg_models, speakers, include_speakers=True),
            "ass": format_ass(seg_models, speakers, include_speakers=True),
        }

    if args.reference:
        annotations = json.loads(args.reference.read_text(encoding="utf-8"))
        if str(annotations.get("job_id")) != args.job_id or annotations.get("subtitle_version") != version:
            parser.error("Reference job ID and subtitle version must match the evaluated inputs.")
        report = evaluate_reference(segments, annotations["cues"], args.samples)
    else:
        report = evaluate_segments(segments, sample_size=args.samples)
        report["reference"] = "same_asr_word_timestamps"
    report["subtitle_version"] = version
    report["exports"] = {
        fmt: {
            "bytes": len(content.encode("utf-8")),
            "ffprobe": probe_subtitle_with_ffprobe(content, fmt),
        }
        for fmt, content in exports_map.items()
    }

    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered)

    if args.reference:
        passed = report["mean_abs_error_ms"] <= 500 and report["blocking_violations"] == 0
    else:
        passed = report["max_abs_error_ms"] <= 500 and report["constraint_violations"] == 0
    if not passed:
        sys.exit(1)
    for fmt, info in report["exports"].items():
        if info["ffprobe"].get("checked") and not info["ffprobe"].get("ok"):
            print(f"Subtitle export {fmt} failed ffprobe validation.", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
