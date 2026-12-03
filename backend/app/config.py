from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR.parent / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "production"] = "development"
    log_json: bool = False
    sentry_dsn: SecretStr | None = None
    release_version: str | None = None
    auth_signing_key: SecretStr | None = None
    min_storage_free_bytes: int = Field(default=0, ge=0)
    frontend_origin: str = "http://localhost:5173"
    data_dir: Path = BASE_DIR / "data"
    db_path: Path = BASE_DIR / "data" / "db.sqlite3"
    database_url: SecretStr | None = None
    mysql_lock_wait_seconds: int = Field(default=5, ge=1)
    mysql_read_timeout_seconds: int = Field(default=120, ge=1)
    mysql_write_timeout_seconds: int = Field(default=30, ge=1)
    worker_threads: int = Field(default=4, ge=1)
    inactivity_timeout_seconds: int = Field(default=120, ge=1)
    redis_url: SecretStr | None = None
    redis_stream: str = "mediascribe:jobs"
    worker_concurrency: int = Field(default=1, ge=1)
    job_lease_seconds: int = Field(default=60, ge=3)
    job_attempt_timeout_seconds: int = Field(default=7200, ge=1)
    job_max_attempts: int = Field(default=3, ge=1)
    max_upload_bytes: int = Field(default=2 * 1024 ** 3, ge=1)
    max_media_seconds: int = Field(default=4 * 60 * 60, ge=1)
    media_tool_timeout_seconds: int = Field(default=900, ge=1)
    asr_window_seconds: int = Field(default=120, ge=5, le=600)

    segment_llm_enabled: bool = True
    segment_pause_ms: int = Field(default=700, ge=100, le=5000)
    subtitle_min_duration_ms: int = Field(default=1000, ge=200, le=5000)
    subtitle_max_duration_ms: int = Field(default=8000, ge=2000, le=30000)
    subtitle_cjk_line_chars: int = Field(default=20, ge=8, le=60)
    subtitle_latin_line_chars: int = Field(default=42, ge=16, le=120)
    subtitle_max_lines: int = Field(default=2, ge=1, le=4)
    subtitle_bilingual_max_lines: int = Field(default=4, ge=2, le=8)
    subtitle_latin_cps: float = Field(default=20, gt=0)
    subtitle_cjk_cps: float = Field(default=10, gt=0)
    video_render_concurrency: int = Field(default=1, ge=1)
    video_render_timeout_seconds: int = Field(default=1800, ge=1)
    dub_tts_timeout_seconds: int = Field(default=45, ge=1, le=300)
    dub_tts_max_retries: int = Field(default=2, ge=0, le=4)
    dub_max_tempo: float = Field(default=1.35, ge=1, le=2)
    export_ttl_seconds: int = Field(default=7 * 24 * 3600, ge=60)
    translation_max_retries: int = Field(default=2, ge=0, le=5)
    topic_chunk_max_chars: int = Field(default=3200, ge=400, le=20000)
    topic_chunk_max_segments: int = Field(default=60, ge=5, le=300)

    llm_base_url: str = "https://api.deepseek.com"
    llm_api_key: SecretStr | None = None
    llm_model: str = Field(default="deepseek-v4-flash", min_length=1)
    llm_input_usd_per_million_tokens: Decimal | None = Field(default=None, ge=0, le=100000)
    llm_output_usd_per_million_tokens: Decimal | None = Field(default=None, ge=0, le=100000)
    llm_timeout_seconds: float = Field(default=180, gt=0)

    kb_answer_mode: Literal["auto", "extractive", "model"] = "auto"
    kb_embedding_base_url: str | None = None
    kb_embedding_api_key: SecretStr | None = None
    kb_embedding_model: str = Field(default="text-embedding-3-small", min_length=1)
    kb_embedding_timeout_seconds: float = Field(default=5, gt=0, le=120)
    kb_semantic_min_score: float = Field(default=0.4, ge=0, le=1)
    kb_index_interval_seconds: int = Field(default=45, ge=5)

    whisper_model_size: str = Field(default="small", min_length=1)
    whisper_device: Literal["cpu", "cuda", "auto"] = "cpu"
    whisper_compute_type: str = Field(default="int8", min_length=1)
    whisper_cpu_threads: int = Field(default=4, ge=1)
    whisper_num_workers: int = Field(default=1, ge=1)
    whisper_language: str | None = None
    whisper_local_files_only: bool = False
    whisper_no_speech_threshold: float = 0.6
    whisper_logprob_threshold: float = -1.0
    whisper_compression_ratio_threshold: float = 2.4

    # Baseline diarization settings. A failed or skipped pass leaves plain text.
    diarization_enabled: bool = True
    diarization_auto_download: bool = True
    diarization_model_dir: Path = BASE_DIR / "data" / "models"
    diarization_embedding_model: str = "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
    diarization_cluster_threshold: float = 0.9
    diarization_min_speaker_share: float = 0.06
    diarization_window_shift_ratio: float = 0.5
    diarization_min_duration_on: float = 0.5
    diarization_min_duration_off: float = 0.5
    diarization_threads: int = Field(default=2, ge=1)
    diarization_max_concurrent: int = Field(default=1, ge=1)
    diarization_max_audio_seconds: float = 4 * 60 * 60

    @field_validator("llm_base_url", "kb_embedding_base_url")
    @classmethod
    def validate_provider_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = urlsplit(value)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise ValueError("Provider URL must be an HTTP(S) endpoint without credentials, query or fragment")
        return value.rstrip("/")

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            try:
                url = make_url(value.get_secret_value())
            except (ArgumentError, ValueError):
                raise ValueError("Invalid MySQL DATABASE_URL") from None
            if url.get_backend_name() == "sqlite":
                raise ValueError("DATABASE_URL must use MySQL. Import old SQLite files with utils.import_sqlite_to_mysql")
            if url.drivername != "mysql+pymysql" or not url.host or not url.database:
                raise ValueError("DATABASE_URL must use mysql+pymysql with a host and database")
        return value

    @property
    def llm_requires_key(self) -> bool:
        host = urlsplit(self.llm_base_url).hostname or ""
        return host == "deepseek.com" or host.endswith((".aliyuncs.com", ".deepseek.com"))

    @model_validator(mode="after")
    def apply_environment_settings(self) -> Self:
        if "db_path" not in self.model_fields_set:
            self.db_path = self.data_dir / "db.sqlite3"
        if "diarization_model_dir" not in self.model_fields_set:
            self.diarization_model_dir = self.data_dir / "models"
        if self.auth_signing_key and len(self.auth_signing_key.get_secret_value().encode()) < 32:
            raise ValueError("AUTH_SIGNING_KEY must have at least 32 bytes")
        if self.app_env == "production" and self.llm_requires_key and (
            not self.llm_api_key or not self.llm_api_key.get_secret_value().strip()
        ):
            raise ValueError("Set LLM_API_KEY for the configured hosted model")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
