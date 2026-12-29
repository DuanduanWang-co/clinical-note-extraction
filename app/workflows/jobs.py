"""Background jobs: submitting returns an id at once, and a fixed number of threads do the work."""
import logging
from queue import Queue
from threading import Lock, Thread
from traceback import extract_tb

from app.core.prompts import CURRENT, load_prompts
from app.providers.base import Provider, ProviderError
from app.repositories.store import Job, Store
from app.workflows.extraction import run_agent

logger = logging.getLogger(__name__)


class QueueFull(RuntimeError):
    """Too many jobs are waiting; no new ones are accepted for now."""


class Jobs:
    def __init__(self, provider: Provider, store: Store, workers: int = 2, max_waiting: int = 20):
        self.provider, self.store, self.max_waiting = provider, store, max_waiting
        self.prompts = load_prompts(*CURRENT)
        self.lock = Lock()
        self.queue: Queue[str] = Queue()

        store.claim()
        # Do not rerun interrupted jobs: they may already have been paid for, so the submitter decides
        store.fail_running("The service stopped before this job finished. Please submit it again.")
        for job_id in store.queued():
            self.queue.put(job_id)
        for _ in range(workers):
            # Daemon threads: stopping the service does not wait minutes for a model call
            Thread(target=self._work, daemon=True).start()

    def submit(self, note: str, owner_id: int) -> Job:
        with self.lock:  # keep simultaneous submissions within the limit
            if len(self.store.queued()) >= self.max_waiting:
                raise QueueFull
            job_id = self.store.add(note, owner_id)
        job = self.store.get(job_id)
        self.queue.put(job_id)
        return job

    def _work(self) -> None:
        while True:
            job_id = self.queue.get()
            try:
                self._run(job_id)
            except Exception as error:  # e.g. a failed write; keep the thread alive for later jobs
                log_error(job_id, error)

    def _run(self, job_id: str) -> None:
        try:
            job = self.store.get(job_id)
            extract, _, revise = CURRENT
            self.store.start(job_id, self.provider.model, {"extract": extract, "revise": revise})
            self.store.succeed(job_id, run_agent(self.provider, job.note, self.prompts))
        except ProviderError as error:
            self.store.fail(job_id, str(error))
        except Exception as error:
            log_error(job_id, error)
            self.store.fail(job_id, "Internal error")


def log_error(job_id: str, error: Exception) -> None:
    """Log only the type and place: the exception text may contain the note."""
    place = extract_tb(error.__traceback__)[-1]
    logger.error("Job %s failed: %s at %s:%s", job_id, type(error).__name__, place.filename, place.lineno)
