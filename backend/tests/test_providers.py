import io
import json
import unittest
import wave
from unittest.mock import patch

import httpx
from app.config import Settings
from app.providers.llm import LLMError, OpenAICompatibleProvider
from app.services.summaries import (
    build_summary_prompt,
    detect_language_local,
    transcript_too_brief,
)
from faster_whisper.audio import decode_audio
from pydantic import ValidationError


class OpenAICompatibleProviderTests(unittest.TestCase):
    def provider(
        self, handler, *, api_key="test-key", requires_key=True,
        base_url="https://model.example/compatible-mode/v1", model="qwen-plus",
    ):
        transport = httpx.MockTransport(handler)
        client = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
            transport=transport,
        )
        with patch("app.providers.llm.httpx.Client", return_value=client) as make_client:
            provider = OpenAICompatibleProvider(
                base_url,
                model,
                api_key,
                30,
                requires_key=requires_key,
            )
            self.assertEqual(
                make_client.call_args.kwargs["headers"],
                {"Authorization": f"Bearer {api_key}"} if api_key else {},
            )
        self.addCleanup(provider.close)
        return provider

    def test_compatible_endpoint_path_and_payload(self):
        messages = [{"role": "user", "content": "生成中文纪要"}]

        def handle(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.path, "/compatible-mode/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            self.assertEqual(json.loads(request.content), {
                "model": "qwen-plus", "messages": messages, "max_tokens": 128,
            })
            return httpx.Response(200, json={"choices": [
                {"message": {"content": " 中文纪要 ", "reasoning_content": "internal"}}
            ]})

        self.assertEqual(self.provider(handle).chat(messages, max_tokens=128), "中文纪要")

    def test_deepseek_v4_uses_the_output_budget_for_final_text(self):
        def handle(request):
            self.assertEqual(request.url.path, "/chat/completions")
            self.assertEqual(json.loads(request.content)["thinking"], {"type": "disabled"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "项目纪要"}}]})

        provider = self.provider(
            handle, base_url="https://api.deepseek.com", model="deepseek-v4-flash"
        )
        self.assertEqual(provider.chat([], max_tokens=256), "项目纪要")

    def test_error_does_not_return_remote_body(self):
        provider = self.provider(lambda _: httpx.Response(401, text="private debug content"))
        with self.assertRaisesRegex(LLMError, r"HTTP 401\.$"):
            provider.chat([], max_tokens=32)

    def test_incomplete_or_empty_output_is_an_error(self):
        for choice in [
            {"message": {"content": "  "}},
            {"message": {"content": "unfinished"}, "finish_reason": "length"},
        ]:
            with self.subTest(choice=choice):
                provider = self.provider(lambda _: httpx.Response(200, json={"choices": [choice]}))
                with self.assertRaises(LLMError):
                    provider.chat([], max_tokens=32)

    def test_missing_hosted_key_is_reported_before_http(self):
        provider = self.provider(lambda _: self.fail("Unexpected request"), api_key="")
        with self.assertRaisesRegex(LLMError, "LLM_API_KEY"):
            provider.chat([], max_tokens=32)


class AudioDependencyTests(unittest.TestCase):
    def test_faster_whisper_can_decode_pcm(self):
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(b"\0\0" * 1600)
        audio.seek(0)
        self.assertEqual(len(decode_audio(audio)), 1600)


class ChineseMeetingTests(unittest.TestCase):
    def test_whisper_transcript_without_spaces_selects_chinese(self):
        transcript = "今天我们回顾上传和转写的进度，确定本周发布计划并安排下一次内部测试。"
        self.assertFalse(transcript_too_brief(transcript))
        prompt, language, _ = build_summary_prompt(transcript, "minutes", "auto", None, None)
        self.assertIn("Chinese", language)
        self.assertIn(f"Write the entire summary in {language}", prompt)
        self.assertTrue(transcript_too_brief("会议结束"))

    def test_mixed_han_transcript_cannot_be_mistaken_for_korean(self):
        with patch("app.services.summaries.detect", return_value="ko"):
            self.assertEqual(
                detect_language_local("今天的項目例會确认了測試計劃，上周完成文件上傳與普通話轉寫。"),
                "Chinese (Simplified)",
            )
            self.assertEqual(detect_language_local("오늘 회의에서 다음 주 계획을 확인했습니다."), "Korean")

    def test_hosted_key_required_in_production(self):
        with self.assertRaisesRegex(ValidationError, "LLM_API_KEY"):
            Settings(_env_file=None, app_env="production", llm_base_url="https://api.deepseek.com", llm_api_key="")
        self.assertFalse(
            Settings(_env_file=None, app_env="production", llm_base_url="http://localhost:11434/v1").llm_requires_key
        )


if __name__ == "__main__":
    unittest.main()
