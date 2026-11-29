import base64
import json

import httpx
import pytest

from app.config import Settings
from app.providers.fun_asr import AsrProviderError
from app.providers.qwen_audio_asr import QwenAudioAsrProvider
from app.providers.registry import build_asr_provider
from tests.test_fun_asr import FakeConnection, finished_event, provider_for, result_event, wav_bytes


def settings():
    return Settings(_env_file=None, asr_provider="qwen-audio-asr",
                    fun_asr_workspace="test-space", fun_asr_api_key="test-key")


def test_diarized_recording_preserves_anonymous_speakers_in_all_transcript_reads(client):
    audio = wav_bytes(seconds=1)
    labels = [0, 1, 0, None]

    def respond(request):
        assert request.url.host == "test-space.cn-beijing.maas.aliyuncs.com"
        body = json.loads(request.content)
        assert body["model"] == "qwen-audio-3.1-asr-flash"
        assert body["parameters"]["speaker_diarization_enabled"] is True
        data = body["input"]["messages"][0]["content"][0]["input_audio"]["data"]
        assert base64.b64decode(data.split(",", 1)[1]) == audio
        rows = [{"sentence_id": i+1, "text": f"第{i+1}句。", "sentence_end": True,
                 "speaker_id": label, "channel_id": 0, "begin_time": i*200, "end_time": (i+1)*200}
                for i, label in enumerate(labels)]
        return httpx.Response(200, json={"output": {"sentence": rows[-1], "sentences": rows}})

    cfg = settings()
    assert isinstance(build_asr_provider(cfg), QwenAudioAsrProvider)
    client.app.state.asr_provider = QwenAudioAsrProvider(cfg, transport=httpx.MockTransport(respond))
    sid = client.post("/api/sessions", json={"patient_name": "虚构角色测试"}).json()["id"]
    path = f"/api/sessions/{sid}"
    assert client.post(path + "/audio", files={"file": ("meeting.wav", audio, "audio/wav")}).status_code == 201
    response = client.post(path + "/transcript")
    assert response.status_code == 200, response.text
    transcript = response.json()["transcript"]
    assert [s["speaker"] for s in transcript["segments"]] == ["speaker_0", "speaker_1", "speaker_0", "未知"]
    assert transcript["has_reliable_timestamps"]
    assert client.get(path + "/transcript").json() == transcript
    assert client.get(path + "/live/snapshot").json()["transcript"] == transcript


def test_ws_incremental_and_final_speaker_match(tmp_path):
    events = [result_event("第一句。", sentence_id=1), result_event("第二句。", sentence_id=2)]
    events[0]["payload"]["output"]["sentence"]["speaker_id"] = 0
    events[1]["payload"]["output"]["sentence"]["channel_id"] = 0
    provider = provider_for(FakeConnection([*events, finished_event()]))
    audio = tmp_path / "voice.wav"
    audio.write_bytes(wav_bytes())
    live = []
    result = provider.transcribe(audio, audio.name, on_segment=lambda seq, s: live.append(s))
    assert tuple(live) == result.segments
    assert [s.speaker for s in live] == ["speaker_0", "未知"]


def test_external_speaker_id_is_visible_live_and_replays_as_the_same_segment(client):
    sid = client.post("/api/sessions", json={"patient_name": "外部转录测试"}).json()["id"]
    path = f"/api/sessions/{sid}"
    client.post(path + "/transcript/stream").raise_for_status()
    segment = {"seq": 0, "text": "今天来复查。", "speaker_id": 0}
    payload = {"request_id": "batch-one", "expected_revision": 0, "segments": [segment]}
    result = client.post(path + "/transcript/stream/segments", json=payload)
    assert result.status_code == 200, result.text
    assert result.json()["segments"][0]["speaker"] == "speaker_0"
    del segment["speaker_id"]
    segment["speaker"] = "speaker_0"
    replay = client.post(path + "/transcript/stream/segments", json=payload)
    assert replay.json() == result.json()
    assert client.get(path + "/live/snapshot").json()["transcript"] == result.json()
    segment["speaker_id"] = 1
    assert client.post(path + "/transcript/stream/segments", json=payload).status_code == 422


def test_diarization_rejects_partial_response_and_multichannel_audio(tmp_path):
    def respond(request):
        return httpx.Response(200, json={"output": {"sentences": [{"sentence_end": False, "text": "片段"}]}})

    provider = QwenAudioAsrProvider(settings(), transport=httpx.MockTransport(respond))
    audio = tmp_path / "voice.wav"
    audio.write_bytes(wav_bytes())
    with pytest.raises(AsrProviderError) as error:
        provider.transcribe(audio, audio.name)
    assert error.value.code == "asr_invalid_sentence"
    audio.write_bytes(wav_bytes(channels=2))
    with pytest.raises(AsrProviderError) as error:
        provider.transcribe(audio, audio.name)
    assert error.value.code == "asr_invalid_audio"
