import asyncio
from pathlib import Path
from typing import Protocol

from ..config import settings
from ..services.job_state import JobError
from ..services.usage import provider_call

VOICES = {
    "zh": ("zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural"),
    "en": ("en-US-JennyNeural", "en-US-GuyNeural"),
    "ja": ("ja-JP-NanamiNeural", "ja-JP-KeitaNeural"),
    "ko": ("ko-KR-SunHiNeural", "ko-KR-InJoonNeural"),
    "fr": ("fr-FR-DeniseNeural", "fr-FR-HenriNeural"),
    "es": ("es-ES-ElviraNeural", "es-ES-AlvaroNeural"),
    "de": ("de-DE-KatjaNeural", "de-DE-ConradNeural"),
}


class TTSProvider(Protocol):
    name: str
    model: str

    def synthesize(self, text: str, *, voice: str, rate: int, output: Path) -> None: ...


class EdgeTTSProvider:
    name = "edge-tts"
    model = "edge-neural-7.3.1"

    def synthesize(self, text: str, *, voice: str, rate: int, output: Path) -> None:
        from edge_tts import Communicate

        async def save() -> None:
            await asyncio.wait_for(
                Communicate(text, voice, rate=f"{rate:+d}%").save(str(output)),
                timeout=settings.dub_tts_timeout_seconds,
            )

        try:
            with provider_call(self.name, voice):
                asyncio.run(save())
        except Exception as error:
            raise JobError(
                "ERR_TTS_PROVIDER",
                "Speech synthesis failed or timed out.",
                retryable=True,
            ) from error


def get_tts_provider() -> TTSProvider:
    return EdgeTTSProvider()
