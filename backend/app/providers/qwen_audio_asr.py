"""Recorded mono audio with session-local speaker IDs, using DashScope's native HTTP API."""
from __future__ import annotations

import base64
import re
import wave
from pathlib import Path

import httpx

from app.config import Settings
from app.constants import ALLOWED_AUDIO_EXTENSIONS
from app.providers.base import AsrResult
from app.providers.fun_asr import AsrProviderError, dashscope_segment


class QwenAudioAsrProvider:
    model = "qwen-audio-3.1-asr-flash"
    name = f"qwen-audio-asr:{model}"
    is_mock = False

    def __init__(self, settings: Settings, *, transport=None) -> None:
        workspace = settings.fun_asr_workspace.strip()
        if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", workspace):
            raise ValueError("qwen-audio-asr 需要在 ZHENLU_FUN_ASR_WORKSPACE 填写北京地域的百炼业务空间 ID。")
        self.url = f"https://{workspace}.cn-beijing.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
        self.api_key = settings.fun_asr_api_key.get_secret_value().strip()
        if not self.api_key or any(c in self.api_key for c in "\r\n"):
            raise ValueError("请在 ZHENLU_FUN_ASR_API_KEY 配置对应业务空间的密钥。")
        self.timeout = settings.fun_asr_timeout_seconds
        if not 1 <= self.timeout <= 3600:
            raise ValueError("ZHENLU_FUN_ASR_TIMEOUT_SECONDS 应为 1 至 3600 秒。")
        self.transport = transport

    def transcribe(self, audio_path: Path, original_filename: str) -> AsrResult:
        suffix = audio_path.suffix.lower() or Path(original_filename).suffix.lower()
        mime = ALLOWED_AUDIO_EXTENSIONS.get(suffix)
        if not mime:
            raise AsrProviderError("asr_unsupported_format", "请上传支持的单声道录音，例如 WAV 或 MP3。")
        parameters = {"format": suffix[1:], "speaker_diarization_enabled": True}
        if suffix == ".wav":
            try:
                with wave.open(str(audio_path), "rb") as wav:
                    if wav.getnchannels() != 1 or wav.getnframes() > 300 * wav.getframerate():
                        raise AsrProviderError("asr_invalid_audio", "此模式支持最长 5 分钟的单声道录音。")
                    parameters["sample_rate"] = str(wav.getframerate())
            except (wave.Error, EOFError, OSError) as exc:
                raise AsrProviderError("asr_invalid_audio", "无法读取 WAV，请检查录音文件。") from exc
        data = base64.b64encode(audio_path.read_bytes()).decode("ascii")
        content = {"type": "input_audio", "input_audio": {"data": f"data:{mime};base64,{data}"}}
        payload = {"model": self.model, "parameters": parameters,
                   "input": {"messages": [{"role": "user", "content": [content]}]}}
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
                response = client.post(self.url, json=payload, headers={
                    "Authorization": f"Bearer {self.api_key}", "X-DashScope-SSE": "disable",
                })
                response.raise_for_status()
                body = response.json()
        except httpx.HTTPStatusError as exc:
            raise AsrProviderError("asr_request_failed", f"语音服务返回 HTTP {exc.response.status_code}，请核对模型权限、地域和录音规格。") from None
        except (httpx.RequestError, ValueError):
            raise AsrProviderError("asr_service_error", "无法读取语音服务的响应，请稍后重试。") from None
        output = body.get("output") if isinstance(body, dict) else None
        rows = output.get("sentences") if isinstance(output, dict) else None
        if not isinstance(rows, list) or not rows:
            raise AsrProviderError("asr_missing_sentences", "语音服务未返回分句结果，请检查录音或模型配置。")
        segments = []
        for row in rows:
            if not isinstance(row, dict) or row.get("sentence_end") is not True or not isinstance(row.get("text"), str):
                raise AsrProviderError("asr_invalid_sentence", "语音服务返回了不完整的分句结果。")
            if not row["text"].strip():
                continue
            segments.append(dashscope_segment(row, row["text"]))
        if not segments:
            raise AsrProviderError("asr_empty_result", "录音中没有可保存的语句。")
        usage = body.get("usage")
        metrics = {"model": self.model, "sentence_count": len(segments)}
        if isinstance(usage, dict):
            metrics.update({k: usage[k] for k in ("input_tokens", "output_tokens", "total_tokens", "duration")
                            if type(usage.get(k)) is int and usage[k] >= 0})
        return AsrResult(tuple(segments), self.name, False, "und",
                         "说话人编号仅在本次录音内有效。医生或患者角色根据问诊内容判断。", metrics)
