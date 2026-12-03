import logging
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import NotRequired, Protocol, TypedDict

from faster_whisper import WhisperModel

from ..config import settings
from ..services.usage import provider_call

LOGGER = logging.getLogger(__name__)


class ASRWord(TypedDict):
    start: float
    end: float
    text: str
    probability: float


class ASRSegment(TypedDict):
    start: float
    end: float
    text: str
    words: NotRequired[list[ASRWord]]


@dataclass
class ChunkTranscription:
    """Text and segment timings relative to the input file, in seconds."""

    text: str
    segments: list[ASRSegment] = field(default_factory=list)


class ASRProvider(Protocol):
    """A local or cloud implementation returning the same transcript format."""

    def transcribe(
        self, audio_path: Path, *, language: str | None = None, word_timestamps: bool = False,
    ) -> ChunkTranscription: ...


class FasterWhisperProvider:
    def __init__(self) -> None:
        self._model: WhisperModel | None = None
        self._load_lock = Lock()

    def load(self) -> WhisperModel:
        with self._load_lock:
            if self._model is None:
                LOGGER.info("Loading Whisper model %s on %s", settings.whisper_model_size, settings.whisper_device)
                self._model = WhisperModel(
                    settings.whisper_model_size,
                    device=settings.whisper_device,
                    compute_type=settings.whisper_compute_type,
                    cpu_threads=settings.whisper_cpu_threads,
                    num_workers=settings.whisper_num_workers,
                    local_files_only=settings.whisper_local_files_only,
                )
                LOGGER.info("Whisper model loaded")
            return self._model

    def transcribe(
        self, audio_path: Path, *, language: str | None = None, word_timestamps: bool = False,
    ) -> ChunkTranscription:
        with provider_call("faster-whisper", settings.whisper_model_size) as metrics:
            segments, info = self.load().transcribe(
                str(audio_path),
                language=language or settings.whisper_language,
                word_timestamps=word_timestamps,
                beam_size=5,
                condition_on_previous_text=False,
                vad_filter=True,
                vad_parameters={"threshold": 0.1, "min_silence_duration_ms": 500, "speech_pad_ms": 300},
            )
            duration = getattr(info, "duration", None)
            if duration is not None:
                metrics["audio_ms"] = round(duration * 1000)
            complete = list(segments)
            timed: list[ASRSegment] = []
            for segment in complete:
                text = segment.text.strip()
                if not text:
                    continue
                probable_silence = (
                    segment.no_speech_prob > settings.whisper_no_speech_threshold
                    and segment.avg_logprob < settings.whisper_logprob_threshold
                )
                if probable_silence or segment.compression_ratio > settings.whisper_compression_ratio_threshold:
                    continue
                row: ASRSegment = {"start": segment.start, "end": segment.end, "text": text}
                if word_timestamps:
                    row["words"] = [{
                        "start": word.start, "end": word.end, "text": word.word,
                        "probability": word.probability,
                    } for word in segment.words or []]
                timed.append(row)

            # Keep the original live transcript text and filter the stored timings.
            # The whole-file path already assembles its text from those timings.
            return ChunkTranscription(
                text=" ".join(seg.text for seg in complete).strip(),
                segments=timed,
            )


_local_provider = FasterWhisperProvider()


def get_asr_provider() -> ASRProvider:
    return _local_provider


def preload_asr() -> None:
    try:
        _local_provider.load()
    except Exception:
        LOGGER.exception("Could not preload Whisper; the next transcription will try again")
