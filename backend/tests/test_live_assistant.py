from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.models import AdvisorRun, AdvisorState, TranscriptSegment, utcnow
from app.providers.clinical_advisor import AdvisorResult
from app.providers.dialogue import DialogueResult, QwenDialogueProvider, explicit_role
from app.providers.qwen_client import DraftProviderError, QwenJsonClient
from app.services.advice_state import recover_advisor_runs
from app.services.live_assistant import ClinicalAdvisorWorker, claim_advice, control_advisor, execute_advice
from app.services.live_roles import claim_roles, execute_roles
from tests.test_fun_asr import FakeConnection, finished_event, provider_for, result_event, wav_bytes
from tests.test_live_transcript import append, new_stream


class RecordingAdvisor:
    name = "test-clinical-advisor"

    def __init__(self):
        self.calls = []
        self.during_call = None
        self.error = None

    def suggest(self, context):
        self.calls.append(context)
        if self.during_call:
            self.during_call()
        if self.error:
            raise self.error
        return AdvisorResult(({
            "category": "examination", "title": "核实发热线索",
            "topic_key": None, "existing_item_id": None, "history_field_keys": [],
            "suggestion": "可核实体温并结合查体评估。", "rationale": "当前有症状描述。",
            "limitations": "仅凭当前转录无法判断病因。",
            "evidence": [{"segment_id": context["segments"][0]["id"], "kind": "clue",
                          "quote": context["segments"][0]["text"][:100]}],
            "missing_information": ["当前转录未记录实测体温"],
        },), {"model": "test", "usage": {"prompt_tokens": 100, "completion_tokens": 20},
              "estimated_cost_cny": 0.01, "cost_status": "estimated"})


@pytest.fixture
def advisor_client(settings, monkeypatch):
    advisor = RecordingAdvisor()
    monkeypatch.setattr("app.main.build_clinical_advisor", lambda settings: advisor)
    settings.live_assistant_enabled = True
    settings.live_assistant_debounce_seconds = 0
    settings.live_assistant_min_interval_seconds = 0
    settings.job_worker_enabled = False
    with TestClient(create_app(settings)) as client:
        yield client, advisor


def analyze(client, sid):
    claimed = claim_advice(client.app, sid)
    assert claimed is not None
    execute_advice(client.app, *claimed)
    return claimed


def status(client, sid):
    return client.get(f"/api/sessions/{sid}/assistant/advice").json()


def history(client, sid):
    return client.get(f"/api/sessions/{sid}/assistant/advice/history").json()["items"]


class RecordingRoleProvider:
    name = "role-test"
    is_mock = True

    def __init__(self):
        self.during_call = None
        self.invalid = False
        self.unassigned = False

    def structure(self, document):
        if self.during_call:
            self.during_call()
        roles = []
        for s in document.segments:
            role = explicit_role(s.speaker, s.text)
            if role == "未知" and not self.unassigned:
                role = "医生" if "查体" in s.text else "患者" if "来看" in s.text else "未知"
            role = role or "未知"
            refs = [s.id] if role != "未知" else []
            roles.append({"segment_id": s.id, "role": role, "source_segment_ids": ["foreign"] if self.invalid else refs})
        return DialogueResult(tuple(roles), {"cost_status": "not_billed"})


def test_streaming_roles_appear_before_completion_and_can_be_revised(advisor_client):
    client, advisor = advisor_client
    client.app.state.settings.dialogue_provider = "qwen"
    provider = client.app.state.dialogue_provider = RecordingRoleProvider()
    sid = new_stream(client)
    base = f"/api/sessions/{sid}"
    transcript = client.post(base + "/transcript/stream/segments", json={
        "request_id": "first", "expected_revision": 0,
        "segments": [
            {"seq": 0, "speaker_id": 0, "text": "我先为您查体，再看看检查结果。"},
            {"seq": 1, "speaker_id": 1, "text": "我这几天咳嗽，今天来看看。"},
            {"seq": 2, "text": "【重叠语音】"},
            {"seq": 3, "text": "医生：哪里痛？患者：这里。"},
            {"seq": 4, "text": "病人：我咳嗽三天了。"},
            {"seq": 5, "speaker": "医生", "text": "患者：咳嗽。"},
        ],
    }).json()
    doctor, patient, _, _, labelled_patient, _ = [s["id"] for s in transcript["segments"]]
    def snapshot():
        return client.get(base + "/live/snapshot").json()

    # A stored hint produced under the old three-role schema must not break snapshots.
    with client.app.state.db.session_factory() as db:
        db.get(TranscriptSegment, patient).live_role = {"segment_id": patient, "role": "家属", "role_basis": "inferred",
            "content_kind": "speech", "source_segment_ids": [patient], "transcript_revision": 1}
        db.commit()
    immediate = snapshot()["speaker_roles"]
    assert [(r["segment_id"], r["role"], r["role_basis"]) for r in immediate] == [(labelled_patient, "患者", "explicit")]
    provider.during_call = lambda: append(client, sid, revision=1, seq=6, text="家属：我是她女儿。")
    batch = claim_roles(client.app, sid)
    assert batch.targets == {doctor, patient}
    assert claim_roles(client.app, sid) is None
    execute_roles(client.app, batch)
    live = snapshot()
    assert live["transcript"]["state"] == "streaming" and live["transcript"]["revision"] == 2
    assert live["transcript"]["segments"][:6] == transcript["segments"]
    assert live["transcript"]["segments"][0]["speaker"] == "speaker_0" and client.get(base).json()["dialogue"] is None
    assert [r for r in live["speaker_roles"] if r["role_basis"] == "inferred"] == [
        {"segment_id": src, "role": role, "source_segment_ids": [src], "role_basis": "inferred",
         "content_kind": "speech", "transcript_revision": 1} for src, role in [(doctor, "医生"), (patient, "患者")]
    ]
    assert snapshot()["speaker_roles"] == live["speaker_roles"]
    provider.during_call = None
    provider.invalid = True
    execute_roles(client.app, claim_roles(client.app, sid))
    assert claim_roles(client.app, sid) is None
    analyze(client, sid)
    assert snapshot()["speaker_roles"] == live["speaker_roles"]
    assert status(client, sid)["current"]["suggestions"][0]["sources"][0] == transcript["segments"][0]
    append(client, sid, revision=2, seq=7, text="还有其他要补充的吗？")
    provider.invalid, provider.unassigned = False, True
    while batch := claim_roles(client.app, sid):
        execute_roles(client.app, batch)
    assert all(r["role_basis"] == "explicit" for r in snapshot()["speaker_roles"])


def test_cancelled_role_analysis_cannot_publish_after_reenable(advisor_client):
    client, _ = advisor_client
    client.app.state.settings.dialogue_provider = "qwen"
    provider = client.app.state.dialogue_provider = RecordingRoleProvider()
    sid = new_stream(client)
    base = f"/api/sessions/{sid}"
    append(client, sid, text="今天来看咳嗽。")
    provider.during_call = lambda: client.put(base + "/assistant/advice/settings", json={"enabled": False})
    execute_roles(client.app, claim_roles(client.app, sid))
    client.put(base + "/assistant/advice/settings", json={"enabled": True})
    assert client.get(base + "/live/snapshot").json()["speaker_roles"] == []


def test_role_worker_covers_long_burst_while_clinical_request_is_blocked(settings, monkeypatch):
    advisor = RecordingAdvisor()
    started, release = Event(), Event()
    def wait_for_timeout():
        started.set()
        release.wait(10)
        raise DraftProviderError("draft_timeout", "模型请求超时。")
    advisor.during_call = wait_for_timeout
    monkeypatch.setattr("app.main.build_clinical_advisor", lambda cfg: advisor)
    def role_response(request):
        messages = json.loads(request.content)["messages"]
        segments = json.loads(messages[1]["content"])["segments"]
        labels = {"嗯。": "未知", "我先为您查体。": "医生", "我来看咳嗽。": "患者"}
        roles = [{"segment_id": s["id"], "role": labels[s["text"]], "source_segment_ids": []} for s in segments]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"roles": roles})}}]})
    provider = QwenDialogueProvider(QwenJsonClient("https://test.example/v1", "test-model", "test-key",
                                                  transport=httpx.MockTransport(role_response)))
    monkeypatch.setattr("app.main.build_dialogue_provider", lambda cfg: provider)
    settings.dialogue_provider = "qwen"
    settings.job_worker_enabled = settings.live_assistant_enabled = True
    settings.job_poll_interval_seconds = 0.05
    settings.live_assistant_debounce_seconds = settings.live_assistant_min_interval_seconds = 0
    with TestClient(create_app(settings)) as client:
        sid = new_stream(client)
        base = f"/api/sessions/{sid}"
        lines = ["嗯。" if i == 9 else "我先为您查体。" if i % 2 == 0 else "我来看咳嗽。" for i in range(25)]
        raw = client.post(base + "/transcript/stream/segments", json={"request_id": "burst", "expected_revision": 0,
            "segments": [{"seq": i, "text": line} for i, line in enumerate(lines)]}).json()
        try:
            assert started.wait(3)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                snapshot = client.get(base + "/live/snapshot").json()
                if len(snapshot["speaker_roles"]) == 24 and snapshot["speaker_role_status"] == "idle":
                    break
                time.sleep(0.03)
            assert snapshot["transcript"] == raw and snapshot["transcript"]["state"] == "streaming"
            assert [r["segment_id"] for r in snapshot["speaker_roles"]] == [s["id"] for s in raw["segments"] if s["seq"] != 9]
            assert all(r["source_segment_ids"] == [r["segment_id"]] for r in snapshot["speaker_roles"])
            assert snapshot["speaker_role_status"] == "idle" and snapshot["assistant"]["active_run_id"]
            jobs = client.get(base + "/jobs").json()["items"]
            assert sum(j["operation"] == "live_roles" and j["status"] == "succeeded" for j in jobs) == 4
        finally:
            release.set()


def test_advice_sources_are_session_scoped_and_do_not_modify_record(advisor_client):
    client, advisor = advisor_client
    sid, other = new_stream(client), new_stream(client)
    append(client, sid)
    append(client, other, text="另一个病例的私有内容。")
    analyze(client, sid)
    result = status(client, sid)["current"]
    assert result["requires_clinician_review"] and not result["medical_references_retrieved"]
    assert result["transcript_revision"] == 1 and result["transcript_state"] == "streaming"
    suggestion = result["suggestions"][0]
    assert suggestion["basis_kind"] == "model_reasoning"
    assert suggestion["sources"][0]["text"] == "患者：咳嗽三天。"
    assert suggestion["evidence"] == [{"segment_id": suggestion["source_segment_ids"][0],
                                        "kind": "clue", "quote": "患者：咳嗽三天。"}]
    assert suggestion["limitations"] == "仅凭当前转录无法判断病因。"
    assert client.get(f"/api/sessions/{sid}/live/snapshot").json()["assistant"]["current"]["suggestions"] == [suggestion]
    assert "私有内容" not in json.dumps(advisor.calls, ensure_ascii=False)
    assert "patient_name" not in advisor.calls[0]
    assert client.get(f"/api/sessions/{sid}").json()["draft"] is None
    assert history(client, other) == []
    # No need to spend again for an already successful, unchanged snapshot.
    with client.app.state.db.session_factory() as db:
        control_advisor(db, sid)
    assert claim_advice(client.app, sid) is None


def test_saved_advice_without_evidence_details_still_loads(advisor_client):
    client, _ = advisor_client
    sid = new_stream(client)
    append(client, sid)
    rid, _ = analyze(client, sid)
    with client.app.state.db.session_factory() as db:
        run = db.get(AdvisorRun, rid)
        run.suggestions = [{key: value for key, value in suggestion.items() if key not in {"evidence", "limitations"}}
                           for suggestion in run.suggestions]
        db.commit()
    old_suggestion = history(client, sid)[0]["suggestions"][0]
    assert old_suggestion["evidence"] == [] and old_suggestion["limitations"] is None
    assert old_suggestion["sources"][0]["text"] == "患者：咳嗽三天。"
    assert status(client, sid)["current"]["suggestions"] == [old_suggestion]


def test_run_publishes_valid_advice_and_records_rejected_items(advisor_client, monkeypatch):
    client, advisor = advisor_client
    original = advisor.suggest

    def mock_suggestions(context):
        result = original(context)
        base = result.suggestions[0]
        s0, s1 = context["segments"]
        return AdvisorResult((
            {**base, "category": "red_flag", "title": "核实胸痛",
             "evidence": [{"segment_id": s0["id"], "kind": "clue", "quote": "胸痛"}]},
            {**base, "category": "red_flag", "title": "核实呼吸情况",
             "evidence": [{"segment_id": s1["id"], "kind": "clue", "quote": "呼吸费力"}]},
            {**base, "evidence": [{"segment_id": s1["id"], "kind": "clue", "quote": "修改过的原话"}]},
        ), result.metadata)

    monkeypatch.setattr(advisor, "suggest", mock_suggestions)
    sid = new_stream(client)
    assert append(client, sid, text="患者：没有胸痛。").status_code == 200
    assert append(client, sid, revision=1, seq=1, text="医生：查体时看到患者呼吸费力。").status_code == 200
    analyze(client, sid)

    run = status(client, sid)["current"]
    assert run["status"] == "succeeded"
    clarification, warning = run["suggestions"]
    assert clarification["category"] == "clarification" and clarification["item_id"]
    assert clarification["evidence"][0]["quote"] == "患者：没有胸痛。"
    assert warning["category"] == "red_flag" and warning["title"] == "核实呼吸情况"
    assert run["metrics"]["suggestion_validation"] == [
        {"index": 0, "action": "downgraded", "code": "red_flag_needs_verification"},
        {"index": 2, "action": "discarded", "code": "evidence_quote_mismatch"},
    ]
    assert run["metrics"]["usage"]["prompt_tokens"] == 100


@pytest.mark.parametrize("has_evidence", [False, True])
def test_previous_warning_is_checked_before_republishing_but_history_is_preserved(advisor_client, has_evidence):
    client, _ = advisor_client
    sid = new_stream(client)
    assert append(client, sid, text="患者：没有胸痛。").status_code == 200
    rid, _ = analyze(client, sid)
    with client.app.state.db.session_factory() as db:
        run = db.get(AdvisorRun, rid)
        saved = run.suggestions[0]
        warning = {**saved, "category": "red_flag", "title": "胸痛警示"}
        if has_evidence:
            warning["evidence"] = [{"segment_id": saved["source_segment_ids"][0], "kind": "clue", "quote": "胸痛"}]
        else:
            del warning["evidence"]
        run.suggestions = [warning]
        run.metrics = {}
        db.commit()

    assert status(client, sid)["current"]["suggestions"][0]["category"] == "clarification"
    assert append(client, sid, revision=1, seq=1, text="没有其他情况。").status_code == 200
    previous = status(client, sid)["previous"]["suggestions"][0]
    assert previous["category"] == "clarification" and previous["item_id"] is None
    assert history(client, sid)[0]["suggestions"][0]["category"] == "red_flag"


def test_mismatched_existing_item_does_not_suppress_a_new_topic(advisor_client, monkeypatch):
    client, advisor = advisor_client
    original = advisor.suggest

    def mock_suggestions(context):
        result = original(context)
        prior_item = context["tracked_items"][0] if context["tracked_items"] else None
        source = context["segments"][-1]
        topic_key = "patient.rash.onset" if prior_item else "patient.cough.onset"
        return AdvisorResult(({
            **result.suggestions[0], "category": "follow_up", "title": source["text"], "topic_key": topic_key,
            "existing_item_id": prior_item["id"] if prior_item else None,
            "evidence": [{"segment_id": source["id"], "kind": "clue", "quote": source["text"]}],
        },), result.metadata)

    monkeypatch.setattr(advisor, "suggest", mock_suggestions)
    sid = new_stream(client)
    assert append(client, sid, text="患者：咳嗽三天。").status_code == 200
    analyze(client, sid)
    previous_id = status(client, sid)["current"]["suggestions"][0]["item_id"]
    response = client.patch(f"/api/sessions/{sid}/items/{previous_id}", json={
        "expected_revision": 1, "actor": "医生甲", "status": "resolved",
    })
    assert response.status_code == 200
    assert append(client, sid, revision=1, seq=1, text="患者：今天发现皮疹。").status_code == 200
    analyze(client, sid)

    run = status(client, sid)["current"]
    next_item, = run["suggestions"]
    assert next_item["topic_key"] == "patient.rash.onset" and next_item["existing_item_id"] is None
    assert next_item["item_id"] and next_item["item_id"] != previous_id
    assert run["metrics"]["suggestion_validation"] == [
        {"index": 0, "action": "repaired", "code": "item_topic_mismatch"},
    ]
    items = client.get(f"/api/sessions/{sid}/items").json()["items"]
    assert {item["id"]: item["status"] for item in items} == {
        previous_id: "resolved", next_item["item_id"]: "open",
    }


def test_new_sentences_coalesce_and_superseded_results_never_become_current(advisor_client):
    client, advisor = advisor_client
    sid = new_stream(client)
    append(client, sid)

    def newer_text():
        assert append(client, sid, revision=1, seq=1, text="患者：没有发热。").status_code == 200
        assert append(client, sid, revision=2, seq=2, text="医生：是否气促？").status_code == 200

    advisor.during_call = newer_text
    analyze(client, sid)
    assert status(client, sid)["current"] is None
    assert status(client, sid)["pending"]
    assert status(client, sid)["previous"]["transcript_revision"] == 1
    assert history(client, sid)[0]["status"] == "superseded"
    advisor.during_call = None
    analyze(client, sid)
    current = status(client, sid)["current"]
    assert current["transcript_revision"] == 3
    assert len(advisor.calls) == 2 and len(advisor.calls[-1]["segments"]) == 3
    usage = client.get(f"/api/sessions/{sid}/usage").json()
    assert usage["advisor_run_count"] == 2
    assert usage["advisor_runs_by_status"] == {"superseded": 1, "succeeded": 1}
    assert usage["reported_tokens"]["prompt_tokens"] == 200
    assert usage["known_estimated_cost_cny"] == 0.02


def test_previous_advice_is_marked_stale_on_new_transcription(advisor_client):
    client, _ = advisor_client
    sid = new_stream(client)
    append(client, sid)
    analyze(client, sid)
    append(client, sid, revision=1, seq=1)
    state = status(client, sid)
    assert state["current"] is None and state["previous"]["transcript_revision"] == 1
    client.post(f"/api/sessions/{sid}/transcript/stream/complete", json={"expected_revision": 2})
    analyze(client, sid)
    assert status(client, sid)["current"]["transcript_state"] == "final"


def test_disable_fences_late_results_and_preserves_usage(advisor_client):
    client, advisor = advisor_client
    sid = new_stream(client)
    append(client, sid)
    advisor.during_call = lambda: client.put(f"/api/sessions/{sid}/assistant/advice/settings", json={"enabled": False})
    analyze(client, sid)
    state = status(client, sid)
    assert not state["enabled"] and not state["pending"] and state["current"] is None
    run = history(client, sid)[0]
    assert run["status"] == "cancelled" and run["metrics"]["usage"]["prompt_tokens"] == 100
    assert claim_advice(client.app, sid) is None
    advisor.during_call = None
    client.put(f"/api/sessions/{sid}/assistant/advice/settings", json={"enabled": True})
    analyze(client, sid)
    assert status(client, sid)["current"]


def test_confirmed_record_fences_in_flight_advice(advisor_client):
    client, advisor = advisor_client
    sid = client.post("/api/sessions", json={"patient_name": "虚构病例"}).json()["id"]
    base = f"/api/sessions/{sid}"
    client.post(base + "/transcript/manual", json={"text": "患者：咳嗽三天。"})
    draft = client.post(base + "/draft").json()["draft"]

    def confirm():
        assert client.post(base + "/confirm", json={"expected_revision": draft["revision"]}).status_code == 200

    advisor.during_call = confirm
    analyze(client, sid)
    assert status(client, sid)["current"] is None
    assert history(client, sid)[0]["status"] == "superseded"
    assert client.get(base).json()["draft"]["fields"] == draft["fields"]


def test_model_failure_can_be_retried_without_affecting_transcript(advisor_client):
    client, advisor = advisor_client
    sid = new_stream(client)
    before = append(client, sid).json()
    advisor.error = DraftProviderError("draft_timeout", "模型请求超时。", {
        "attempts": [{"usage": {"prompt_tokens": 75}}, {"usage": {"prompt_tokens": 50}}],
        "cost_status": "unknown",
    })
    analyze(client, sid)
    assert client.get(f"/api/sessions/{sid}/transcript").json() == before
    assert status(client, sid)["error"]["code"] == "draft_timeout"
    assert not status(client, sid)["pending"]
    assert claim_advice(client.app, sid) is None
    advisor.error = None
    with client.app.state.db.session_factory() as db:
        control_advisor(db, sid)
    analyze(client, sid)
    assert status(client, sid)["current"]
    usage = client.get(f"/api/sessions/{sid}/usage").json()
    assert usage["reported_tokens"]["prompt_tokens"] == 225
    assert usage["advisor_runs_with_unknown_or_partial_cost"] == 1


def test_advice_claim_is_atomic_and_expired_result_is_fenced(advisor_client):
    client, _ = advisor_client
    sid = new_stream(client)
    append(client, sid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: claim_advice(client.app, sid), range(2)))
    claimed = [c for c in claims if c]
    assert len(claimed) == 1
    append(client, sid, revision=1, seq=1)
    with client.app.state.db.session_factory() as db:
        state = db.get(AdvisorState, sid)
        state.lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
        assert recover_advisor_runs(db) == 1
    execute_advice(client.app, *claimed[0])
    state = status(client, sid)
    assert state["current"] is None and state["pending"] and state["active_run_id"] is None
    assert history(client, sid)[0]["status"] == "interrupted"
    analyze(client, sid)
    assert status(client, sid)["current"]["transcript_revision"] == 2


def test_debounce_throttle_and_session_budget(advisor_client):
    client, advisor = advisor_client
    cfg = client.app.state.settings
    cfg.live_assistant_debounce_seconds = 2
    cfg.live_assistant_min_interval_seconds = 10
    cfg.live_assistant_max_runs_per_session = 2
    sid = new_stream(client)
    append(client, sid)
    assert claim_advice(client.app, sid) is None

    def age_queue(*, age_last=False):
        with client.app.state.db.session_factory() as db:
            state = db.get(AdvisorState, sid)
            state.pending_since = utcnow() - timedelta(seconds=3)
            if age_last:
                state.last_started_at = utcnow() - timedelta(seconds=11)
            db.commit()

    age_queue()
    analyze(client, sid)
    append(client, sid, revision=1, seq=1)
    age_queue()
    assert claim_advice(client.app, sid) is None
    age_queue(age_last=True)
    analyze(client, sid)
    append(client, sid, revision=2, seq=2)
    age_queue(age_last=True)
    assert claim_advice(client.app, sid) is None
    assert status(client, sid)["error"]["code"] == "advice_run_limit"
    assert len(advisor.calls) == 2
    assert len(client.get(f"/api/sessions/{sid}/transcript").json()["segments"]) == 3


def test_disabled_global_setting_never_calls_provider(client):
    sid = new_stream(client)
    append(client, sid)
    assert claim_advice(client.app, sid) is None
    assert not status(client, sid)["available"]
    assert client.post(f"/api/sessions/{sid}/assistant/advice/refresh").json()["code"] == "live_assistant_disabled"


def test_worker_shutdown_fences_in_flight_result(advisor_client):
    client, advisor = advisor_client
    sid = new_stream(client)
    append(client, sid)
    started, release = Event(), Event()

    def delayed_response():
        started.set()
        assert release.wait(5)

    advisor.during_call = delayed_response
    worker = ClinicalAdvisorWorker(client.app)
    worker.start()
    try:
        assert started.wait(3)
        worker.stop()
        assert status(client, sid)["active_run_id"] is None
        assert history(client, sid)[0]["status"] == "interrupted"
    finally:
        release.set()
        worker.thread.join(3)
    assert not worker.thread.is_alive()
    assert status(client, sid)["current"] is None
    assert history(client, sid)[0]["metrics"]["usage"]["prompt_tokens"] == 100


def test_background_advice_arrives_before_asr_completes(settings, monkeypatch):
    advisor = RecordingAdvisor()
    monkeypatch.setattr("app.main.build_clinical_advisor", lambda settings: advisor)
    settings.live_assistant_enabled = True
    settings.job_worker_enabled = True
    settings.job_poll_interval_seconds = 0.05
    settings.live_assistant_debounce_seconds = 0
    settings.live_assistant_min_interval_seconds = 0
    connection = FakeConnection([result_event("患者：咳嗽三天。")])
    with TestClient(create_app(settings)) as client:
        client.app.state.asr_provider = provider_for(connection)
        sid = client.post("/api/sessions", json={"patient_name": "虚构实时音频"}).json()["id"]
        base = f"/api/sessions/{sid}"
        client.post(base + "/audio", files={"file": ("demo.wav", wav_bytes(), "audio/wav")})
        job = client.post(base + "/jobs", json={"operation": "transcribe"}).json()
        try:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                advice = status(client, sid)
                if advice["current"]:
                    break
                time.sleep(0.02)
            assert advice["current"], advice
            assert client.get(base + f"/jobs/{job['id']}").json()["status"] == "running"
            assert client.get(base + "/transcript").json()["state"] == "streaming"
        finally:
            connection.incoming.put(json.dumps(finished_event()))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            done = client.get(base + f"/jobs/{job['id']}").json()
            if done["status"] != "running":
                break
            time.sleep(0.02)
        assert done["status"] == "succeeded", done
        assert client.get(base + "/transcript").json()["state"] == "final"
