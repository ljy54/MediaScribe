"""Exercise media upload, durable jobs, SSE and word timestamps."""

import argparse
import json
import mimetypes
from pathlib import Path
from time import monotonic

from smoke_auth import (
    add_auth_arguments,
    get_json,
    refresh,
    smoke_client,
    smoke_password,
)


def verify(
    url: str,
    media: Path,
    language: str | None,
    timeout: float,
    *,
    email: str,
    team_id: str | None,
    password: str,
) -> dict:
    media_type = mimetypes.guess_type(media.name)[0] or "application/octet-stream"
    with smoke_client(url, email, team_id, password) as client:
        start = monotonic()
        with media.open("rb") as file:
            response = client.post(
                "/api/v1/assets", files={"file": (media.name, file, media_type)}
            )
        response.raise_for_status()
        asset_id = response.json()["id"]
        payload = {"asset_id": asset_id, "type": "TRANSCRIBE", "language": language}
        response = client.post("/api/v1/jobs", json=payload)
        response.raise_for_status()
        job_id = response.json()["id"]
        endpoint = f"/api/v1/jobs/{job_id}"
        duplicate = client.post("/api/v1/jobs", json=payload)
        duplicate.raise_for_status()
        if duplicate.status_code != 200 or duplicate.json()["id"] != job_id:
            raise RuntimeError(
                "Submitting the same asset and options created another job."
            )

        statuses: list[str] = []
        previous_revision = 0
        while not statuses or statuses[-1] not in ("DONE", "FAILED", "CANCELED"):
            if monotonic() - start > timeout:
                raise TimeoutError(f"Job {job_id} did not finish in time.")
            with client.stream(
                "GET",
                endpoint + "/events",
                headers={"Last-Event-ID": str(previous_revision)},
            ) as stream:
                if stream.status_code == 401:
                    refresh(client)
                    continue
                stream.raise_for_status()
                for line in stream.iter_lines():
                    if monotonic() - start > timeout:
                        raise TimeoutError(f"Job {job_id} did not finish in time.")
                    if not line.startswith("data: "):
                        continue
                    event = json.loads(line[6:])
                    if event["revision"] != previous_revision + 1:
                        raise RuntimeError(
                            "SSE history skipped or duplicated a revision."
                        )
                    previous_revision = event["revision"]
                    if not statuses or statuses[-1] != event["status"]:
                        statuses.append(event["status"])
                    if event["status"] in ("DONE", "FAILED", "CANCELED"):
                        break
            if statuses and statuses[-1] in ("DONE", "FAILED", "CANCELED"):
                break
            refresh(client)

        end = monotonic()
        job = get_json(client, endpoint)
        if job["status"] != "DONE" or statuses[-1:] != ["DONE"]:
            raise RuntimeError(
                f"Job {job_id} failed: {job['error_code']} {job['error_message']}"
            )

        words = 0
        previous_start = -1
        last_end = 0
        for offset in range(0, job["segment_count"], 250):
            page = get_json(
                client, endpoint + "/segments", params={"offset": offset, "limit": 250}
            )
            for row in page["items"]:
                start_ms, end_ms = row["start_ms"], row["end_ms"]
                if not previous_start <= start_ms < end_ms <= job["duration_ms"]:
                    raise RuntimeError(
                        "Transcript segments are outside the media timeline."
                    )
                previous_start = start_ms
                last_end = max(last_end, end_ms)
                for word in row["words"]:
                    if not start_ms <= word["start_ms"] < word["end_ms"] <= end_ms:
                        raise RuntimeError("A word is outside its segment.")
                    words += 1
        if not words:
            raise RuntimeError("No word timestamps were returned.")
        return {
            "job_id": job_id,
            "duration_ms": job["duration_ms"],
            "end_to_end_seconds": round(end - start, 2),
            "sse_statuses": statuses,
            "stage_seconds": {
                stage["stage"]: round(stage["metrics"]["elapsed_ms"] / 1000, 3)
                for stage in job["stages"]
            },
            "segments": job["segment_count"],
            "words": words,
            "last_segment_end_ms": last_end,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("media", type=Path)
    parser.add_argument("--url", default="http://localhost:5173")
    parser.add_argument("--language")
    parser.add_argument("--timeout", type=float, default=1200)
    add_auth_arguments(parser)
    args = parser.parse_args()
    print(
        json.dumps(
            verify(
                args.url,
                args.media,
                args.language,
                args.timeout,
                email=args.email,
                team_id=args.team_id,
                password=smoke_password(),
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
