from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import PROJECT_ROOT, Settings
from app.device_state import read_device_state
from app.database import Database
from app.errors import setup_exception_handlers
from app.providers.registry import build_asr_provider, build_draft_provider
from app.providers.assistant import build_assistant_provider
from app.providers.dialogue import build_dialogue_provider
from app.providers.clinical_advisor import build_clinical_advisor
from app.routers import assistant, audio, dialogue, drafts, follow_up, jobs, live_assistant, records, sessions, transcripts
from app.services.live_assistant import ClinicalAdvisorWorker
from app.services.live_roles import LiveRoleWorker
from app.services.advice_state import recover_advisor_runs
from app.services.job_state import recover_expired, recover_legacy_states
from app.services.jobs import JobWorker
from app.schemas import HealthOut

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        app.state.asr_provider = build_asr_provider(settings)
        app.state.draft_provider = build_draft_provider(settings)
        app.state.assistant_provider = build_assistant_provider(settings)
        app.state.dialogue_provider = build_dialogue_provider(settings)
        app.state.clinical_advisor = build_clinical_advisor(settings) if settings.live_assistant_enabled else None
        database = Database(settings.database_url)
        database.create_all()

        app.state.db = database
        with database.session_factory() as db:
            recover_expired(db)
            recover_legacy_states(db)
            recover_advisor_runs(db)
        worker = JobWorker(app) if settings.job_worker_enabled else None
        if worker:
            worker.start()
        advisor_worker = ClinicalAdvisorWorker(app) if settings.live_assistant_enabled and settings.job_worker_enabled else None
        if advisor_worker:
            advisor_worker.start()
        role_worker = LiveRoleWorker(app) if advisor_worker and settings.dialogue_provider == "qwen" else None
        if role_worker:
            role_worker.start()
        logger.info(
            "诊录助手启动：ASR=%s，草稿=%s，数据库=%s",
            app.state.asr_provider.name,
            app.state.draft_provider.name,
            settings.database_url,
        )
        try:
            yield
        finally:
            if role_worker:
                role_worker.stop()
            if advisor_worker:
                advisor_worker.stop()
            if worker:
                worker.stop()
            database.dispose()

    app = FastAPI(
        title=settings.app_name,
        version="0.4.0",
        description=(
            "诊录助手原型：增量音频转写、结构化病历、审核确认、会话问答及实时临床建议，"
            "支持患者档案、复诊回顾、跨次事项、持久化处理任务和失败恢复。"
        ),
        lifespan=lifespan,
    )
    app.state.settings = settings

    @app.middleware("http")
    async def device_gate(request: Request, call_next):
        state = read_device_state(settings.device_state_file)
        # 断开后仍允许保存正在编辑的内容，其他新写操作暂停。
        saving_work = (
            request.method == "PATCH" and request.url.path.endswith("/draft")
        ) or (
            request.method == "POST" and request.url.path.endswith("/transcript/manual")
        )
        if (state["managed"] and not state["connected"]
                and request.method not in ("GET", "HEAD", "OPTIONS")
                and not saving_work):
            return JSONResponse(status_code=423, content={
                "code": "device_disconnected", "message": "设备已断开，请重新连接后继续。"
            })
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    setup_exception_handlers(app)

    app.include_router(sessions.router, prefix="/api")
    app.include_router(follow_up.router, prefix="/api")
    app.include_router(audio.router, prefix="/api")
    app.include_router(transcripts.router, prefix="/api")
    app.include_router(drafts.router, prefix="/api")
    app.include_router(records.router, prefix="/api")
    app.include_router(jobs.router, prefix="/api")
    app.include_router(assistant.router, prefix="/api")
    app.include_router(dialogue.router, prefix="/api")
    app.include_router(live_assistant.router, prefix="/api")

    @app.get("/api/health", response_model=HealthOut, tags=["系统"])
    def health(request: Request) -> dict:
        asr_provider = request.app.state.asr_provider
        draft_provider = request.app.state.draft_provider
        return {
            "status": "ok",
            "asr_provider": asr_provider.name,
            "asr_is_mock": asr_provider.is_mock,
            "draft_provider": draft_provider.name,
            "draft_is_mock": draft_provider.is_mock,
            "assistant_provider": request.app.state.assistant_provider.name,
            "assistant_is_mock": request.app.state.assistant_provider.is_mock,
            "job_worker_enabled": settings.job_worker_enabled,
            "dialogue_provider": request.app.state.dialogue_provider.name,
            "clinical_advisor": request.app.state.clinical_advisor.name if request.app.state.clinical_advisor else None,
            "live_assistant_enabled": settings.live_assistant_enabled,
            "live_assistant_worker_enabled": settings.live_assistant_enabled and settings.job_worker_enabled,
        }

    @app.get("/api/device/status", tags=["系统"])
    def device_status() -> dict:
        return read_device_state(settings.device_state_file)

    frontend = PROJECT_ROOT / "frontend" / "dist"
    if settings.device_state_file and (frontend / "index.html").is_file():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    else:
        @app.get("/", include_in_schema=False)
        def root() -> dict:
            return {"name": settings.app_name, "docs": "/docs", "health": "/api/health"}

    return app


app = create_app()
