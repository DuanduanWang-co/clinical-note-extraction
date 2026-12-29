"""HTTP API. Start with: python -m uvicorn app.api.main:create_app --factory

Everything except /health and the docs pages needs an access key, created with manage.py.
There is no HTTPS yet, so keys and notes travel in plain text: local use only, do not expose it with --host.
"""
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.models import ExtractionRequest, JobOut
from app.core.config import load_settings
from app.providers.base import Provider
from app.providers.deepseek import DeepSeekProvider
from app.repositories.store import Store, User
from app.services.auth import hash_key
from app.workflows.jobs import Jobs, QueueFull


def create_app(provider: Provider | None = None, store: Store | None = None, **limits: int) -> FastAPI:
    # Build these at startup so a missing key, prompt file or database fails immediately
    settings = load_settings()
    provider = provider or DeepSeekProvider(settings)
    store = store or Store(settings.database_path)
    jobs = Jobs(provider, store, **limits)
    app = FastAPI(title="Clinical Note Extraction", version="0.1.0",
                  description="For learning and demonstration only, not for clinical decisions. "
                              "English notes only. Do not submit real patient data.")

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # The default error echoes the input; strip it so notes do not end up in the caller's logs
        details = [{"loc": d["loc"], "msg": d["msg"], "type": d["type"]} for d in error.errors()]
        return JSONResponse(status_code=422, content={"detail": details})

    bearer = HTTPBearer(auto_error=False, description="Access key created with manage.py")

    def authenticate(sent: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
        """Checks the database on every request, so disabling or rotating a key applies immediately."""
        user = store.find_user(hash_key(sent.credentials)) if sent else None
        if user is None:
            raise HTTPException(401, "Missing or invalid access key", headers={"WWW-Authenticate": "Bearer"})
        return user

    CurrentUser = Annotated[User, Depends(authenticate)]

    @app.get("/health")
    def health() -> dict[str, str]:
        """Only shows that the service is running; does not check the model."""
        return {"status": "ok"}

    @app.post("/v1/extractions", status_code=202)
    def submit(request: ExtractionRequest, response: Response, user: CurrentUser) -> JobOut:
        """Submit a note and get an id back at once; extraction runs in the background."""
        try:
            job = jobs.submit(request.note, user.id)
        except QueueFull:
            raise HTTPException(503, "Too many jobs are waiting, try again later",
                                headers={"Retry-After": "60"}) from None
        response.headers["Location"] = f"/v1/extractions/{job.id}"
        return JobOut.build(job)

    @app.get("/v1/extractions/{job_id}")
    def read(job_id: str, user: CurrentUser) -> JobOut:
        """Get progress, and the result once finished. Users can only see their own submissions."""
        job = store.get(job_id)
        # Same answer for someone else's id and an unknown id, so existence is not revealed
        if job is None or (user.role != "reviewer" and job.owner_id != user.id):
            raise HTTPException(404, "No such id")
        return JobOut.build(job)

    return app
