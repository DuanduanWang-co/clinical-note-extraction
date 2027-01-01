"""HTTP API and review pages. Start with: python -m uvicorn app.api.main:create_app --factory

Every /v1 route needs an access key, created with manage.py.
This server has no HTTPS of its own, so do not expose it with --host.
compose.yaml puts an HTTPS proxy in front.
"""
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.models import (
    AnswerOut,
    CodeIn,
    CodeOut,
    CodeSearchIn,
    DetailOut,
    ExtractionRequest,
    ItemIn,
    JobOut,
    ListOut,
    ModelOut,
    QuestionIn,
    ResultOut,
    ReviewIn,
    SearchOut,
    SummaryOut,
    UserOut,
)
from app.core.config import ROOT, load_settings
from app.core.monitoring import (
    HEALTHY,
    REQUESTS,
    SECONDS,
    WAITING,
    configure_logging,
    count_tokens,
    log,
    log_error,
)
from app.providers.base import Provider, ProviderError
from app.providers.catalog import Catalog, Choice, ModelUnavailable
from app.repositories.codes import CodeLibrary
from app.repositories.store import Job, Store, User
from app.schema import Item
from app.services.auth import hash_key
from app.services.verification import contains, verify
from app.workflows.coding import Coder, can_have_code
from app.workflows.extraction import CheckedItem
from app.workflows.jobs import Jobs, LimitReached, QueueFull
from app.workflows.questions import Questions, TooManyQuestions

DOCS = ("/docs", "/redoc", "/openapi.json")  # these pages load scripts from a CDN

MAX_ID = 2**63 - 1  # largest integer SQLite can store


def create_app(provider: Provider | None = None, store: Store | None = None, catalog: Catalog | None = None,
               library: CodeLibrary | None = None, **limits: int) -> FastAPI:
    # Build these at startup so a wrong model setting, prompt file or database fails immediately
    configure_logging()
    settings = load_settings()
    if library is None and provider is None and catalog is None:  # tests pass their own, or go without
        if settings.codes_path.is_file():
            library = CodeLibrary(settings.codes_path)
        else:
            log("codes_off", reason="No ICD-10-CM library. See pipelines/prepare_icd10.py")
    catalog = catalog or (Catalog.only(provider) if provider else Catalog.from_settings(settings))
    store = store or Store(settings.database_path)
    daily_questions = limits.pop("daily_questions", settings.daily_questions)
    jobs = Jobs(catalog, store, coder=Coder(library) if library else None,
                **{"daily_notes": settings.daily_notes, **limits})
    questions = Questions()
    app = FastAPI(title="Clinical Note Extraction", version="0.1.0",
                  description="For learning and demonstration only, not for clinical decisions. "
                              "English notes only. Do not submit real patient data.")

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # The default error echoes the input; strip it so notes do not end up in the caller's logs
        details = [{"loc": d["loc"], "msg": d["msg"], "type": d["type"]} for d in error.errors()]
        return JSONResponse(status_code=422, content={"detail": details})

    @app.exception_handler(TooManyQuestions)
    def too_many_questions(request: Request, error: TooManyQuestions) -> JSONResponse:
        return JSONResponse(status_code=503, headers={"Retry-After": "10"},
                            content={"detail": "Too many questions at once, try again in a moment"})

    @app.exception_handler(LimitReached)
    def limit_reached(request: Request, error: LimitReached) -> JSONResponse:
        time = datetime.now(UTC)
        wait = 86400 - (time.hour * 3600 + time.minute * 60 + time.second)
        return JSONResponse(status_code=429, headers={"Retry-After": str(wait)}, content={
            "detail": "You have reached today's limit for the shared key. It resets at midnight UTC. "
                      "Your own API key has no limit."})

    @app.exception_handler(ProviderError)
    def model_failed(request: Request, error: ProviderError) -> JSONResponse:
        return JSONResponse(status_code=502, content={"detail": str(error)})

    @app.middleware("http")
    async def add_headers(request: Request, call_next) -> Response:
        request_id, started = uuid4().hex, monotonic()
        try:
            response = await call_next(request)
        except Exception as error:  # handled here because the server would log the text, perhaps with a note
            log_error("request_error", error, request=request_id)
            response = JSONResponse(status_code=500, content={"detail": f"Internal error ({request_id})"})
        # The route pattern, not the address: an unknown address could contain anything
        route = getattr(request.scope.get("route"), "path", None) or "other"
        seconds = monotonic() - started
        REQUESTS.labels(request.method, route, response.status_code).inc()
        SECONDS.labels(route).observe(seconds)
        if route not in ("/health", "/metrics") or response.status_code >= 400:
            log("request", request=request_id, method=request.method, route=route,
                status=response.status_code, ms=round(seconds * 1000),
                user=getattr(request.state, "user_id", None))
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        if request.url.path.startswith("/v1/"):
            response.headers["Cache-Control"] = "no-store"  # keep notes out of the browser cache
        elif not request.url.path.startswith(DOCS):
            response.headers["Cache-Control"] = "no-cache"
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        return response

    bearer = HTTPBearer(auto_error=False, description="Access key created with manage.py")

    def authenticate(request: Request,
                     sent: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
        """Checks the database on every request, so disabling or rotating a key applies immediately."""
        user = store.find_user(hash_key(sent.credentials)) if sent else None
        if user is None:
            raise HTTPException(401, "Missing or invalid access key", headers={"WWW-Authenticate": "Bearer"})
        request.state.user_id = user.id
        return user

    CurrentUser = Annotated[User, Depends(authenticate)]

    def choose_model(
            user: CurrentUser,  # checked first, so only signed-in callers learn about models
            x_model: Annotated[str | None, Header(max_length=40, description="Id from /v1/models")] = None,
            x_model_key: Annotated[str | None, Header(
                max_length=300, pattern=r"^[\x21-\x7e]+$",
                description="Your own API key for the model. For this request only, never stored")] = None,
            x_model_name: Annotated[str | None, Header(
                max_length=100, pattern=r"^[\x21-\x7e]+$",
                description="Another model name at the same provider. Only with your own key")] = None,
    ) -> Choice:
        try:
            return catalog.choose(x_model, x_model_key or "", x_model_name or "")
        except ModelUnavailable as error:
            raise HTTPException(400, str(error)) from None

    ChosenModel = Annotated[Choice, Depends(choose_model)]

    def visible_job(job_id: str, user: CurrentUser) -> Job:
        """Same answer for someone else's id and an unknown id, so existence is not revealed."""
        job = store.get(job_id)
        if job is None or (user.role != "reviewer" and job.owner_id != user.id):
            raise HTTPException(404, "No such id")
        return job

    VisibleJob = Annotated[Job, Depends(visible_job)]

    def reviewable_job(job: VisibleJob, user: CurrentUser) -> Job:
        if user.role != "reviewer":
            raise HTTPException(403, "Only reviewers can do this")
        if job.status != "succeeded":
            raise HTTPException(409, "There is no result to review")
        return job

    ReviewableJob = Annotated[Job, Depends(reviewable_job)]

    def detail(job: Job) -> DetailOut:
        result = ResultOut.build(job, *store.review_state(job.id)) if job.result else None
        return DetailOut.build(job, note=job.note, result=result)

    def quoted(content: ItemIn, job: Job) -> Item:
        """Reviewers may word the name freely, but the evidence must still point into the note."""
        if not contains(job.note, content.evidence):
            raise HTTPException(422, "The evidence must be a quote from the note")
        return content.to_item()

    def healthy() -> bool:
        try:
            store.check()
            return jobs.working()
        except Exception as error:
            log_error("database_unavailable", error)
            return False

    @app.get("/health")
    def health() -> JSONResponse:
        """Checks the database and the background workers, but not the model."""
        ok = healthy()
        return JSONResponse(status_code=200 if ok else 503, content={"status": "ok" if ok else "unavailable"})

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        """For Prometheus. Numbers only, no names; the HTTPS proxy does not pass it on."""
        ok = healthy()
        HEALTHY.set(ok)
        if ok:
            WAITING.set(len(store.queued()))
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/me")
    def me(user: CurrentUser) -> UserOut:
        return UserOut(name=user.name, role=user.role, codes=library.version if library else None)

    @app.get("/v1/models")
    def models(user: CurrentUser) -> list[ModelOut]:
        """Models to choose from with the X-Model header; the first is the default."""
        return [ModelOut(id=m.id, label=m.label, model=m.model, host=m.host, needs_key=m.needs_key,
                         has_shared_key=m.id in catalog.shared) for m in catalog.models]

    @app.post("/v1/extractions", status_code=202)
    def submit(request: ExtractionRequest, response: Response, user: CurrentUser,
               choice: ChosenModel) -> JobOut:
        """Submit a note and get an id back at once; extraction runs in the background."""
        try:
            job = jobs.submit(request.note, user.id, choice)
        except QueueFull:
            raise HTTPException(503, "Too many jobs are waiting, try again later",
                                headers={"Retry-After": "60"}) from None
        response.headers["Location"] = f"/v1/extractions/{job.id}"
        return JobOut.build(job)

    @app.get("/v1/extractions")
    def browse(user: CurrentUser, unreviewed: bool = False, limit: Annotated[int, Query(ge=1, le=100)] = 20,
               offset: Annotated[int, Query(ge=0, le=MAX_ID)] = 0) -> ListOut:
        """Newest first. Users see their own submissions, reviewers see everyone's."""
        owner = None if user.role == "reviewer" else user.id
        found, total = store.summaries(owner, unreviewed, limit, offset)
        return ListOut(total=total, extractions=[SummaryOut.build(s) for s in found])

    @app.get("/v1/extractions/{job_id}")
    def read(job: VisibleJob) -> DetailOut:
        """Get progress, and the result once finished. Users can only see their own submissions."""
        return detail(job)

    @app.post("/v1/extractions/{job_id}/items", status_code=201)
    def add_item(content: ItemIn, job: ReviewableJob, user: CurrentUser) -> DetailOut:
        """Add an item the model missed."""
        item = quoted(content, job)
        store.add_item(job.id, user.id, CheckedItem(item, verify(item, job.note), "human"))
        return detail(job)

    @app.post("/v1/extractions/{job_id}/items/{item_id}/review")
    def review_item(item_id: Annotated[int, Path(ge=1, le=MAX_ID)], review: ReviewIn, job: ReviewableJob,
                    user: CurrentUser) -> DetailOut:
        """Decide on one item. The model's output is kept, and every decision is recorded."""
        content = quoted(review.item, job) if review.item else None
        if not store.review_item(job.id, item_id, user.id, review.action, content):
            raise HTTPException(404, "No such item")
        return detail(job)

    def require_library() -> CodeLibrary:
        if library is None:
            raise HTTPException(409, "ICD-10-CM codes are not set up on this service")
        return library

    Codes = Annotated[CodeLibrary, Depends(require_library)]

    @app.post("/v1/codes/search")
    def search_codes(request: CodeSearchIn, user: CurrentUser, codes: Codes) -> list[CodeOut]:
        """Find ICD-10-CM codes by keyword. No model is called. POST keeps the words out of addresses."""
        return [CodeOut.build(candidate) for candidate in codes.search(request.query, 20)]

    @app.post("/v1/extractions/{job_id}/items/{item_id}/code")
    def set_code(item_id: Annotated[int, Path(ge=1, le=MAX_ID)], request: CodeIn, job: ReviewableJob,
                 user: CurrentUser, codes: Codes) -> DetailOut:
        """Confirm the suggested code, choose another, or remove it. Every decision is recorded."""
        stored = next((item for item in store.review_state(job.id)[0] if item.id == item_id), None)
        if stored is None:
            raise HTTPException(404, "No such item")
        if not can_have_code(stored.current) or stored.state in ("removed", "dropped"):
            raise HTTPException(409, "Only diagnoses that the patient has or had can have a code")
        code = codes.find(request.code) if request.code else None
        if request.code and code is None:
            raise HTTPException(422, f"Not a complete ICD-10-CM {codes.version} code")
        store.review_code(job.id, item_id, user.id, stored.current.name, code)
        return detail(job)

    @app.post("/v1/extractions/{job_id}/complete")
    def complete(job: ReviewableJob, user: CurrentUser) -> DetailOut:
        """Sign off the review. Any later change reopens it."""
        if not store.complete_review(job.id, user.id):
            raise HTTPException(409, "Some items are still waiting for a decision")
        return detail(job)

    def ask(step, user: User, choice: Choice, *arguments):
        question_id = store.start_question(user.id, choice.own_key, daily_questions)
        if question_id is None:
            raise LimitReached
        try:
            answer, meter = step(choice.provider, *arguments)
        except TooManyQuestions:
            store.cancel_question(question_id)
            raise
        store.finish_question(question_id, meter.model, meter.prompt_tokens, meter.completion_tokens)
        count_tokens(choice.model_id, meter.prompt_tokens, meter.completion_tokens)
        return answer, meter

    @app.post("/v1/extractions/{job_id}/questions")
    def ask_note(request: QuestionIn, job: VisibleJob, user: CurrentUser, choice: ChosenModel) -> AnswerOut:
        """Answer from this note only, with quotes. Works as soon as the note is submitted."""
        return AnswerOut.build(*ask(questions.about_note, user, choice, job.note, request.question), job.note)

    @app.post("/v1/questions")
    def ask_all(request: QuestionIn, user: CurrentUser, choice: ChosenModel) -> SearchOut:
        """Search the extracted items of every note the caller can see."""
        notes = store.library(None if user.role == "reviewer" else user.id)
        if not notes:
            raise HTTPException(409, "There are no finished notes to search")
        return SearchOut.build(*ask(questions.across, user, choice, notes, request.question), len(notes))

    app.mount("/", StaticFiles(directory=ROOT / "app" / "web", html=True))
    return app
