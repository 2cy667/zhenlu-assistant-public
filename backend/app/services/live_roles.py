"""Small, ordered speaker-attribution batches, independent of clinical advice and ASR jobs."""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import timedelta
from threading import Event, Thread

from sqlalchemy import select, update

from app.constants import CLINICAL_ROLES
from app.models import AdvisorState, ProcessingJob, Transcript, new_id, utcnow
from app.providers.base import TranscriptDocument, TranscriptSegmentData
from app.providers.dialogue import explicit_role, validate_roles
from app.providers.qwen_client import DraftProviderError
from app.services.advice_state import lock_session

logger = logging.getLogger(__name__)
BATCH_SIZE = 8


@dataclass(frozen=True)
class RoleBatch:
    job_id: str
    session_id: str
    document: TranscriptDocument
    source_ids: dict[str, str]
    targets: set[str]


def pending_positions(transcript: Transcript) -> list[int]:
    """Unreviewed sentences first. Revisit recent speech once when context changes."""
    unseen, recent = [], []
    segments = transcript.segments
    for i, segment in enumerate(segments):
        if explicit_role(segment.speaker, segment.text) != "未知":
            continue
        hint = segment.live_role or {}
        if hint.get("role") not in (*CLINICAL_ROLES, "未知"):
            unseen.append(i)
        elif i >= len(segments) - BATCH_SIZE and hint.get("transcript_revision") != transcript.revision:
            recent.append(i)
    return unseen or recent


def claim_roles(app, sid: str) -> RoleBatch | None:
    cfg = app.state.settings
    if not cfg.live_assistant_enabled or cfg.dialogue_provider != "qwen":
        return None
    with app.state.db.session_factory() as db:
        session = lock_session(db, sid)
        state = db.get(AdvisorState, sid)
        now = utcnow()
        if not state or not state.enabled or not state.roles_pending_since or (
            state.roles_pending_since > now - timedelta(seconds=cfg.live_assistant_debounce_seconds)
        ):
            return None
        running = select(ProcessingJob).where(ProcessingJob.session_id == sid,
            ProcessingJob.operation == "live_roles", ProcessingJob.status == "running")
        for job in db.scalars(running):
            if job.lease_expires_at > now:
                return None
            job.status, job.finished_at = "interrupted", now
        t = session.transcript
        positions = (pending_positions(t) if t and not t.is_mock and t.state != "interrupted"
                     and not session.dialogue and not session.confirmed_version else [])
        if not positions:
            state.roles_pending_since = None
            db.commit()
            return None
        first = positions[0]
        end = min(first + BATCH_SIZE, len(t.segments))
        targets = {t.segments[i].id for i in positions if first <= i < end}
        # Short local IDs reduce output tokens. Only real immutable IDs are saved/returned.
        window = t.segments[max(0, first - 2):end + 2]
        source_ids = {str(i): s.id for i, s in enumerate(window)}
        document = TranscriptDocument(t.id, tuple(
            TranscriptSegmentData(str(i), s.seq, s.speaker, s.text, s.start_ms, s.end_ms)
            for i, s in enumerate(window)
        ))
        job_id = new_id()
        db.add(ProcessingJob(id=job_id, session_id=sid, operation="live_roles", dispatch_mode="roles",
            status="running", provider=app.state.dialogue_provider.name, base_revision=t.revision,
            input_hash=hashlib.sha256("|".join(source_ids.values()).encode()).hexdigest(),
            payload={"segment_ids": sorted(targets)}, started_at=now,
            lease_expires_at=now + timedelta(seconds=cfg.qwen_timeout_seconds + 30)))
        db.commit()
        return RoleBatch(job_id, sid, document, source_ids, targets)


def execute_roles(app, batch: RoleBatch) -> None:
    metrics, error = {}, None
    try:
        result = app.state.dialogue_provider.structure(batch.document)
        metrics = result.metadata
        roles = validate_roles({"roles": list(result.roles)}, batch.document)
    except DraftProviderError as exc:
        metrics, error = exc.metadata, (exc.code, exc.message)
    except Exception as exc:
        logger.warning("Live speaker attribution failed (%s)", type(exc).__name__)
        error = ("role_analysis_failed", "角色判断失败，可重试或等待新增转录。")

    with app.state.db.session_factory() as db:
        session = lock_session(db, batch.session_id)
        state = db.get(AdvisorState, session.id)
        job = db.get(ProcessingJob, batch.job_id)
        now = utcnow()
        job.metrics = metrics
        if job.status != "running":
            db.commit()
            return
        job.finished_at = now
        t = session.transcript
        if job.lease_expires_at <= now:
            job.status = "interrupted"
        elif (not state.enabled or session.confirmed_version or session.dialogue or not t
              or t.id != batch.document.id or t.state == "interrupted"):
            job.status = "cancelled"
        elif error:
            job.status, job.error_code, job.error_message = "failed", *error
            # A failed batch stays eligible on refresh or the next append, without a hot retry loop.
            if t.revision == job.base_revision:
                state.roles_pending_since = None
        else:
            by_id = {s.id: s for s in t.segments}
            for item in roles:
                sid = batch.source_ids[item["segment_id"]]
                if sid in batch.targets:
                    by_id[sid].live_role = {
                        "segment_id": sid, "role": item["role"], "content_kind": "speech",
                        "role_basis": "unknown" if item["role"] == "未知" else "inferred",
                        "source_segment_ids": [batch.source_ids[k] for k in item["source_segment_ids"]],
                        "transcript_revision": job.base_revision,
                    }
            job.status = "succeeded"
            state.roles_pending_since = now if pending_positions(t) else None
        db.commit()


class LiveRoleWorker:
    def __init__(self, app):
        self.app = app
        self.stop_event = Event()
        self.thread = Thread(target=self._loop, name="live-speaker-roles", daemon=True)
        self.active_id = None

    def start(self):
        self.thread.start()

    def _loop(self):
        while not self.stop_event.is_set():
            try:
                with self.app.state.db.session_factory() as db:
                    cutoff = utcnow() - timedelta(seconds=self.app.state.settings.live_assistant_debounce_seconds)
                    ids = list(db.scalars(select(AdvisorState.session_id).where(
                        AdvisorState.enabled.is_(True), AdvisorState.roles_pending_since <= cutoff,
                    ).order_by(AdvisorState.roles_pending_since).limit(20)))
                for sid in ids:
                    if self.stop_event.is_set():
                        break
                    batch = claim_roles(self.app, sid)
                    if batch:
                        self.active_id = batch.job_id
                        if self.stop_event.is_set():
                            self._expire()
                            break
                        execute_roles(self.app, batch)
                        self.active_id = None
            except Exception as exc:
                logger.error("Speaker role worker failed (%s)", type(exc).__name__)
            self.stop_event.wait(self.app.state.settings.job_poll_interval_seconds)

    def _expire(self):
        if self.active_id:
            with self.app.state.db.session_factory() as db:
                db.execute(update(ProcessingJob).where(ProcessingJob.id == self.active_id,
                    ProcessingJob.status == "running").values(status="interrupted", finished_at=utcnow()))
                db.commit()

    def stop(self):
        self.stop_event.set()
        self.thread.join(timeout=1)
        self._expire()
