"""Upload a Chinese audio/video sample and check the resulting meeting."""

import argparse
import json
import mimetypes
from pathlib import Path
import re
import time

from smoke_auth import add_auth_arguments, get_json, smoke_client, smoke_password


def contains_chinese(text: str) -> bool:
    han_count = len(re.findall(r"[\u3400-\u9fff]", text))
    return han_count > 0 and han_count * 2 >= sum(char.isalpha() for char in text)


def run(
    url: str,
    media: Path,
    timeout: float,
    summary_length: str,
    context: str | None,
    *,
    email: str,
    team_id: str | None,
    password: str,
) -> dict:
    with smoke_client(url, email, team_id, password) as client:
        start = time.monotonic()
        response = client.post(
            "/api/meetings",
            json={
                "title": f"Transcription of {media.name}",
                "summary_length": summary_length,
                "context": context,
            },
        )
        response.raise_for_status()
        meeting_id = response.json()["id"]
        media_type = mimetypes.guess_type(media.name)[0] or "application/octet-stream"
        with media.open("rb") as file:
            response = client.post(
                f"/api/meetings/{meeting_id}/upload",
                files={"file": (media.name, file, media_type)},
            )
        response.raise_for_status()
        uploaded = time.monotonic()
        stages: dict[str, float] = {}
        while time.monotonic() - uploaded < timeout:
            meeting = get_json(client, f"/api/meetings/{meeting_id}")
            now = time.monotonic()
            stage = meeting["processing_stage"]
            if stage:
                stages.setdefault(stage, round(now - uploaded, 2))
            if meeting["done"]:
                transcript = meeting.get("transcript_text") or ""
                summary = meeting.get("summary_markdown") or ""
                if (
                    not contains_chinese(transcript)
                    or summary.startswith("Error:")
                    or not contains_chinese(summary)
                ):
                    raise RuntimeError(
                        f"Meeting {meeting_id} did not produce a Chinese transcript and summary."
                    )
                export = get_json(client, f"/api/meetings/{meeting_id}/export")
                return {
                    "meeting_id": meeting_id,
                    "media_duration_seconds": export["duration_seconds"],
                    "create_and_upload_seconds": round(uploaded - start, 2),
                    "first_observed_stage_seconds_after_upload": stages,
                    "end_to_end_seconds": round(now - start, 2),
                    "transcript_chars": len(transcript),
                    "summary_chars": len(summary),
                    "title_is_chinese": contains_chinese(meeting["title"]),
                }
            time.sleep(1)
    raise TimeoutError(
        f"Meeting {meeting_id} did not finish within {timeout:g} seconds."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path)
    parser.add_argument("--url", default="http://localhost:5173")
    parser.add_argument("--timeout", type=float, default=1200)
    parser.add_argument(
        "--summary-length",
        choices=("briefing", "essence", "recap", "narrative", "minutes"),
        default="briefing",
    )
    parser.add_argument(
        "--context", help="Optional meeting context passed to the summary model."
    )
    add_auth_arguments(parser)
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.url,
                args.media,
                args.timeout,
                args.summary_length,
                args.context,
                email=args.email,
                team_id=args.team_id,
                password=smoke_password(),
            ),
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
