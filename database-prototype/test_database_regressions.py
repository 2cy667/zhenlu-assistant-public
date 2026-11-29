from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

import audio_chunk
import db
from session import create_session, get_session, update_session_status


@pytest.mark.parametrize("status", ["completed", "cancelled"])
def test_terminal_session_timestamps(clinic_db, status):
    org, doctor = "ORG_TEST", "U_TEST_DOCTOR"
    direct = create_session("direct", org, doctor, status)
    assert direct["ended_at"] is not None
    assert direct["ended_at"] == direct["started_at"]
    assert get_session(org, "direct")["ended_at"] == direct["ended_at"]

    active = create_session("active", org, doctor)
    assert active["ended_at"] is None
    closed = update_session_status(org, "active", status)
    assert closed["ended_at"] is not None
    assert update_session_status(org, "active", status)["ended_at"] == closed["ended_at"]
    assert update_session_status(org, "active", "reviewing")["ended_at"] is None


def test_delayed_failure_cannot_overwrite_acknowledgement(clinic_db, monkeypatch):
    org, session_id = "ORG_TEST", "concurrent"
    create_session(session_id, org, "U_TEST_DOCTOR")
    audio_chunk.save_audio_chunk(org, session_id, 1, 0, 100, 100, "pcm",
                                 "chunk.pcm", 200, "checksum", "uploaded")
    writing = Event()

    def observe_statement(sql):
        if sql.lstrip().upper().startswith(("BEGIN", "UPDATE")):
            writing.set()

    def observed_connection():
        conn = db.get_connection()
        conn.set_trace_callback(observe_statement)
        return conn

    monkeypatch.setattr(audio_chunk, "get_connection", observed_connection)
    with ThreadPoolExecutor(max_workers=1) as executor, closing(db.get_connection()) as confirming:
        with confirming:
            confirming.execute(
                "UPDATE audio_chunks SET upload_status = 'acknowledged' "
                "WHERE org_id = ? AND session_id = ? AND seq = 1", (org, session_id)
            )
            delayed = executor.submit(audio_chunk.update_audio_chunk_status, org, session_id, 1, "failed")
            assert writing.wait(timeout=5), "并发回报未进入写事务"
        with pytest.raises(ValueError, match="acknowledged.*failed"):
            delayed.result(timeout=5)

    assert audio_chunk.get_audio_chunks(org, session_id)[0]["upload_status"] == "acknowledged"
    assert audio_chunk.update_audio_chunk_status(org, session_id, 1, "acknowledged") == "acknowledged"
