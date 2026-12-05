"""Local FastAPI entry point."""
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings
from app.exceptions import AppError
from app.orchestration.workflow import analyze
from app.schemas import AnalysisResponse, QuestionRequest
from app.services.db import ReadOnlyGateway
from app.services.models import OpenAIModel
from app.services.sandbox import run_python


def create_app(settings: Settings | None = None, gateway=None, transport=None, sandbox=run_python) -> FastAPI:
    config = settings or Settings.load()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with httpx.Client(transport=transport) as client:
            app.state.client = client
            app.state.gateway = gateway
            try:
                if gateway is None and config.database_url:
                    app.state.gateway = ReadOnlyGateway(config.database_url)
            except AppError as exc:
                app.state.setup_error = str(exc)
            try:
                yield
            finally:
                if gateway is None and app.state.gateway:
                    app.state.gateway.engine.dispose()

    app = FastAPI(title="Multi-Agent Data Analyst", lifespan=lifespan)

    @app.exception_handler(AppError)
    async def handle_error(_: Request, exc: AppError):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)

    def database(request: Request):
        if request.app.state.gateway is None:
            raise AppError(getattr(request.app.state, "setup_error", "Set DATABASE_URL in .env and restart the backend."))
        return request.app.state.gateway

    @app.get("/health")
    def health():
        return {"status": "ok", "model": config.model, "reviewer_model": config.reviewer_model or config.model,
                "sql_model": config.sql_model, "python_model": config.python_model,
                "openai_configured": bool(config.api_key)}

    @app.get("/api/v1/catalog")
    def catalog(request: Request):
        return database(request).catalog()

    @app.post("/api/v1/questions", response_model=AnalysisResponse)
    def question(body: QuestionRequest, request: Request):
        if not body.question.strip():
            raise AppError("Enter a question about your database.", 422)
        if not config.api_key:
            raise AppError("Set OPENAI_API_KEY in .env and restart the backend.")
        db = database(request)
        schema = db.catalog()
        client = request.app.state.client
        planner = OpenAIModel(client, config.api_key, config.model)
        reviewer = OpenAIModel(client, config.api_key, config.reviewer_model or config.model)
        sql_analyst = OpenAIModel(client, config.api_key, config.sql_model)
        python_analyst = OpenAIModel(client, config.api_key, config.python_model)
        return analyze(body, schema, db, planner, sql_analyst, python_analyst, sandbox, reviewer_model=reviewer)

    # In the Docker image the built UI is served from the same origin as the API.
    ui = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if ui.is_dir():
        app.mount("/", StaticFiles(directory=ui, html=True), name="ui")

    return app


app = create_app()
