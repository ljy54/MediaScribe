from ..db.jobs import RUNNING, TERMINAL, JobStatus, JobType


class JobError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


class LeaseLost(RuntimeError):
    pass


class JobConflict(JobError):
    def __init__(self, message: str):
        super().__init__("ERR_JOB_STATE", message)


def check_transition(
    current: JobStatus,
    target: JobStatus,
    stage: JobStatus,
    *,
    job_type: JobType | None = None,
) -> None:
    if current == JobStatus.QUEUED:
        allowed = {stage, JobStatus.CANCELED}
    elif current == JobStatus.REVIEWING:
        allowed = {JobStatus.QUEUED, JobStatus.CANCELED}
    elif current in RUNNING:
        if current == JobStatus.RENDERING or (
            job_type == JobType.TRANSLATE and current == JobStatus.TRANSLATING
        ):
            next_stage = JobStatus.DONE
        else:
            next_stage = {
                JobStatus.INGESTING: JobStatus.TRANSCRIBING,
                JobStatus.TRANSCRIBING: JobStatus.DIARIZING,
                JobStatus.DIARIZING: JobStatus.SEGMENTING,
                JobStatus.SEGMENTING: JobStatus.TRANSLATING,
                JobStatus.TRANSLATING: JobStatus.SUMMARIZING,
                JobStatus.SUMMARIZING: JobStatus.DONE,
            }[current]
        allowed = {next_stage, JobStatus.FAILED, JobStatus.CANCELED, JobStatus.QUEUED}
        if current == JobStatus.TRANSLATING and job_type != JobType.TRANSLATE:
            allowed.add(JobStatus.REVIEWING)
    elif current in TERMINAL and current != JobStatus.DONE:
        allowed = {JobStatus.QUEUED}
    else:
        allowed = set()
    if target not in allowed:
        raise JobConflict(f"Cannot move a job from {current} to {target}.")
