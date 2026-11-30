from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.providers.clinical_advisor import QwenClinicalAdvisor, build_clinical_advisor, validate_advice
from app.providers.qwen_client import DraftProviderError, QwenJsonClient


CONTEXT = {"transcript_revision": 1, "transcript_complete": False, "segments": [
    {"id": "s1", "seq": 0, "speaker": "患者", "text": "患者：咳嗽三天，没有发热。"},
    {"id": "s2", "seq": 1, "speaker": "医生", "text": "医生：测过体温吗？"},
]}


def suggestion(**changes):
    return {"category": "diagnostic_consideration", "title": "咳嗽病因待鉴别",
            "suggestion": "可结合完整病史与查体评估感染等可能病因。",
            "rationale": "当前主诉为咳嗽，发热情况影响后续鉴别。",
            "limitations": "目前只有患者口述，尚无法区分病因。",
            "evidence": [
                {"segment_id": "s1", "kind": "clue", "quote": "咳嗽三天"},
                {"segment_id": "s1", "kind": "counterpoint", "quote": "没有发热"},
                {"segment_id": "s2", "kind": "context", "quote": "测过体温吗？"},
            ],
            "missing_information": ["年龄、基础病及查体结果"],
            "topic_key": None, "existing_item_id": None, "history_field_keys": [], **changes}


def provider_response(suggestions):
    return {"id": "request-test", "model": "qwen3.7-plus", "usage": {
        "prompt_tokens": 100, "completion_tokens": 50,
    }, "choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"suggestions": suggestions}, ensure_ascii=False),
    }}]}


def test_qwen_advisor_uses_independent_model_and_json_contract(settings):
    settings.qwen_base_url = "https://test.example/v1"
    settings.qwen_api_key = SecretStr("test-secret")
    settings.qwen_model = "record-model"
    settings.assistant_model = "qwen3.7-plus"
    provider = build_clinical_advisor(settings)
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        assert str(request.url) == "https://test.example/v1/chat/completions"
        return httpx.Response(200, json=provider_response([
            suggestion(), suggestion(category="examination"), suggestion(category="treatment"),
        ]))

    provider.client.transport = httpx.MockTransport(respond)
    result = provider.suggest(CONTEXT)
    body = calls[0]
    assert body["model"] == "qwen3.7-plus" and settings.qwen_model == "record-model"
    assert body["enable_thinking"] is False and body["temperature"] == 0
    assert body["response_format"]["json_schema"]["strict"]
    assert body["messages"][0]["role"] == "system"
    assert json.loads(body["messages"][1]["content"]) == CONTEXT
    assert len(result.suggestions) == 3
    assert result.suggestions[0]["evidence"] == suggestion()["evidence"]
    assert result.metadata["prompt_version"] == "clinical-advisor-v4"
    assert result.metadata["schema_version"] == "clinical-advisor-v3"
    assert result.metadata["usage"]["prompt_tokens"] == 100


@pytest.mark.parametrize("changes", [
    {"evidence": [{"segment_id": "other-session-id", "kind": "clue", "quote": "咳嗽三天"}]},
    {"evidence": [{"segment_id": "s2", "kind": "clue", "quote": "咳嗽三天"}]},
    {"evidence": [{"segment_id": "s1", "kind": "clue", "quote": "发热三天"}]},
    {"evidence": [{"segment_id": "s1", "kind": "counterpoint", "quote": "没有发热"}]},
    {"evidence": []}, {"limitations": " "}, {"limitations": None},
    {"category": "definitive_diagnosis"}, {"suggestion": " "}, {"unexpected": "extra"},
    {"history_field_keys": ["allergy_history"]}, {"existing_item_id": "other-patient-task"},
])
def test_advisor_rejects_invalid_evidence_and_schema_and_retains_usage(changes):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=provider_response([suggestion(**changes)]))

    provider = QwenClinicalAdvisor(QwenJsonClient("https://test.example/v1", "qwen3.7-plus", "test-secret",
                                                transport=httpx.MockTransport(respond)))
    with pytest.raises(DraftProviderError) as error:
        provider.suggest(CONTEXT)
    assert error.value.code == "advice_invalid_response"
    assert error.value.metadata["usage"]["prompt_tokens"] == 100
    assert error.value.metadata["suggestion_validation"][0]["action"] == "discarded"
    assert len(calls) == 1


def test_empty_advice_and_duplicate_evidence_are_valid():
    original = suggestion()
    evidence = original["evidence"]
    duplicate = suggestion(evidence=[evidence[0], *evidence])
    responses = iter([[], [duplicate, original]])
    provider = QwenClinicalAdvisor(QwenJsonClient("https://test.example/v1", "qwen3.7-plus", "test-secret",
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=provider_response(next(responses))))))
    assert provider.suggest(CONTEXT).suggestions == ()
    result = provider.suggest(CONTEXT)
    assert len(result.suggestions) == 1 and result.suggestions[0]["evidence"] == evidence


@pytest.mark.parametrize(("speaker", "text", "quote", "inferred_role", "expected_category"), [
    ("患者", "患者：没有胸痛。", "胸痛", None, "clarification"),
    ("医生", "医生：您有没有胸痛？", "胸痛", None, "clarification"),
    ("医生", "您胸痛吗", "胸痛", None, "clarification"),
    ("患者", "患者：如果胸痛应该怎么办？", "胸痛", None, "clarification"),
    ("患者", "患者：我母亲有胸痛。", "胸痛", None, "clarification"),
    ("患者", "患者：我今天胸痛。刚才说错了，没有胸痛。", "我今天胸痛", None, "clarification"),
    ("speaker_0", "我胸痛。", "胸痛", None, "clarification"),
    ("speaker_0", "我胸痛。", "胸痛", "患者", "red_flag"),
    ("患者", "患者：我今天有胸痛。", "胸痛", None, "red_flag"),
    ("患者", "患者：我没有发热，但今天开始胸痛。", "胸痛", None, "red_flag"),
    ("医生", "医生：查体观察到患者呼吸费力。", "呼吸费力", None, "red_flag"),
])
def test_red_flag_uses_original_context(speaker, text, quote, inferred_role, expected_category):
    context = {"segments": [{"id": "s1", "speaker": speaker, "text": text}],
               "speaker_roles": {"s1": inferred_role}}
    raw = suggestion(category="red_flag", title="待评估线索", suggestion="请及时核实引文描述的情况。",
                     rationale="原话报告了需要核实的症状。", limitations="仍需医生结合查体。",
                     evidence=[{"segment_id": "s1", "kind": "clue", "quote": quote}])
    result = validate_advice({"suggestions": [raw]}, context, {})
    card, = result.suggestions
    assert card["category"] == expected_category
    assert card["evidence"][0]["quote"] in text and card["evidence"][0]["quote"] != quote
    assert validate_advice({"suggestions": [card]}, context, result.metadata) == result
    if expected_category == "clarification":
        assert card["rationale"] != raw["rationale"] and card["title"] != raw["title"]
        assert result.metadata["suggestion_validation"] == [
            {"index": 0, "action": "downgraded", "code": "red_flag_needs_verification"},
        ]


def test_qwen_advisor_keeps_valid_items_in_mixed_response():
    warning = suggestion(category="red_flag", evidence=[{"segment_id": "s1", "kind": "clue", "quote": "咳嗽三天"}])
    context = {"segments": [{"id": "s1", "speaker": "患者", "text": "患者：咳嗽三天。"}]}
    bad_quote = suggestion(evidence=[{"segment_id": "s1", "kind": "clue", "quote": "咳嗽五天"}])
    response = provider_response([{}, warning, bad_quote])
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=response))
    provider = QwenClinicalAdvisor(QwenJsonClient("https://test.example/v1", "qwen3.7-plus", "test-secret", transport=transport))

    result = provider.suggest(context)

    assert [card["category"] for card in result.suggestions] == ["red_flag"]
    assert result.metadata["suggestion_validation"] == [
        {"index": 0, "action": "discarded", "code": "invalid_suggestion_schema"},
        {"index": 2, "action": "discarded", "code": "evidence_quote_mismatch"},
    ]
