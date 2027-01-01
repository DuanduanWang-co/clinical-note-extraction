"""Background jobs: submitting returns an id at once, and a fixed number of threads do the work."""
from dataclasses import replace
from queue import Queue
from threading import Lock, Thread
from time import monotonic

from app.core.monitoring import JOBS, count_tokens, log, log_error
from app.core.prompts import CURRENT, load_prompts
from app.providers.base import Provider, ProviderError
from app.providers.catalog import Catalog, Choice
from app.repositories.store import Job, Store
from app.workflows.coding import Coder
from app.workflows.extraction import ExtractionResult, run_agent


class QueueFull(RuntimeError):
    """Too many jobs are waiting; no new ones are accepted for now."""


class LimitReached(RuntimeError):
    """The user has used up today's share of the shared key."""


class Jobs:
    def __init__(self, catalog: Catalog, store: Store, workers: int = 2, max_waiting: int = 20,
                 daily_notes: int = 10, coder: Coder | None = None):
        self.catalog, self.store, self.max_waiting = catalog, store, max_waiting
        self.coder = coder  # None: codes are not suggested
        self.daily_notes = daily_notes
        self.prompts = load_prompts(*CURRENT)
        self.lock = Lock()
        # A provider with a user's own key lives only here, until its job is done
        self.queue: Queue[tuple[str, Provider | None]] = Queue()

        store.claim()
        # Do not rerun interrupted jobs: they may already have been paid for, so the submitter decides
        store.fail_running("The service stopped before this job finished. Please submit it again.")
        for job_id in store.queued():
            if store.get(job_id).own_key:
                # Never fall back to the shared key: someone else would pay
                store.fail(job_id, "The service restarted and your API key is not stored. "
                                   "Please submit it again.")
            else:
                self.queue.put((job_id, None))
        for model in catalog.models:  # start at 0, or Prometheus would miss the first failure
            for status in ("succeeded", "failed"):
                JOBS.labels(model.id, status)
        # Daemon threads: stopping the service does not wait minutes for a model call
        self.threads = [Thread(target=self._work, daemon=True) for _ in range(workers)]
        for thread in self.threads:
            thread.start()

    def working(self) -> bool:
        return all(thread.is_alive() for thread in self.threads)

    def submit(self, note: str, owner_id: int, choice: Choice) -> Job:
        with self.lock:  # keep simultaneous submissions within the limit
            if len(self.store.queued()) >= self.max_waiting:
                raise QueueFull
            if not choice.own_key and self.store.notes_today(owner_id) >= self.daily_notes:
                raise LimitReached
            job_id = self.store.add(note, owner_id, choice.model_id, choice.own_key)
        job = self.store.get(job_id)
        self.queue.put((job_id, choice.provider))
        return job

    def _work(self) -> None:
        while True:
            job_id, provider = self.queue.get()
            try:
                self._run(job_id, provider)
            except Exception as error:  # e.g. a failed write; keep the thread alive for later jobs
                log_error("job_crashed", error, job=job_id)
            del provider  # do not keep a user's key while waiting for the next job

    def _add_codes(self, job_id: str, provider: Provider, result: ExtractionResult) -> ExtractionResult:
        if not self.coder:
            return result
        try:
            return self.coder.add_codes(provider, result)
        except Exception as error:  # the extraction is already paid for, so keep it whatever happens here
            log_error("coding_error", error, job=job_id)
            return replace(result, code_notice="Codes were not suggested: internal error")

    def _run(self, job_id: str, provider: Provider | None) -> None:
        started, model_id, details = monotonic(), "unknown", {}
        try:
            job = self.store.get(job_id)
            model_id = job.model_id or self.catalog.models[0].id
            provider = provider or self.catalog.choose(job.model_id).provider
            extract, _, revise = CURRENT
            versions = self.coder.versions if self.coder else {}
            self.store.start(job_id, provider.model, {"extract": extract, "revise": revise, **versions})
            result = self._add_codes(job_id, provider, run_agent(provider, job.note, self.prompts))
            self.store.succeed(job_id, result)
            count_tokens(model_id, result.prompt_tokens, result.completion_tokens)
            status, details = "succeeded", {"calls": result.calls, "prompt_tokens": result.prompt_tokens,
                                            "completion_tokens": result.completion_tokens}
        except ProviderError as error:
            self.store.fail(job_id, str(error))
            status, details = "failed", {"reason": str(error)}
        except Exception as error:
            log_error("job_error", error, job=job_id)
            self.store.fail(job_id, "Internal error")
            status = "failed"
        JOBS.labels(model_id, status).inc()
        seconds = round(monotonic() - started, 1)
        log("job", job=job_id, model=model_id, status=status, seconds=seconds, **details)
