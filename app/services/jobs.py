"""后台任务：提交后立即返回编号，由固定数量的线程依次执行。

任务和结果只存在内存里，服务重启就会丢失；接入数据库后由数据库保存。
"""
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from queue import Full, Queue
from threading import Lock, Thread
from traceback import extract_tb
from typing import Literal
from uuid import uuid4

from app.providers.base import ProviderError
from app.workflows.extraction import ExtractionResult

logger = logging.getLogger(__name__)
Work = Callable[[], ExtractionResult]
JobStatus = Literal["queued", "running", "succeeded", "failed"]


class QueueFull(RuntimeError):
    """等待中的任务太多，暂时不接新任务。"""


def now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Job:
    id: str
    created_at: datetime
    status: JobStatus = "queued"
    finished_at: datetime | None = None
    result: ExtractionResult | None = None
    error: str | None = None


class Jobs:
    def __init__(self, workers: int = 2, max_waiting: int = 20, keep_finished: int = 200):
        self.keep_finished = keep_finished
        self.jobs: dict[str, Job] = {}
        self.lock = Lock()
        self.queue: Queue[tuple[str, Work]] = Queue(max_waiting)
        for _ in range(workers):
            # 守护线程：停止服务时不必等一次可能长达几分钟的模型调用
            Thread(target=self._work, daemon=True).start()

    def submit(self, work: Work) -> Job:
        job = Job(id=str(uuid4()), created_at=now())
        with self.lock:  # 先登记再执行，避免线程取到还没登记的任务
            try:
                self.queue.put_nowait((job.id, work))
            except Full as error:
                raise QueueFull from error
            self.jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Job | None:
        with self.lock:
            return self.jobs.get(job_id)

    def _update(self, job_id: str, **changes) -> None:
        with self.lock:
            self.jobs[job_id] = replace(self.jobs[job_id], **changes)
            finished = sorted((job for job in self.jobs.values() if job.finished_at),
                              key=lambda job: job.finished_at)
            for job in finished[:-self.keep_finished]:
                del self.jobs[job.id]

    def _work(self) -> None:
        while True:
            job_id, work = self.queue.get()
            self._update(job_id, status="running")
            try:
                changes = {"status": "succeeded", "result": work()}
            except ProviderError as error:
                changes = {"status": "failed", "error": str(error)}
            except Exception as error:
                # 只记类型和位置：异常内容里可能带有病历原文
                place = extract_tb(error.__traceback__)[-1]
                logger.error("任务 %s 出错：%s，%s:%s",
                             job_id, type(error).__name__, place.filename, place.lineno)
                changes = {"status": "failed", "error": "内部错误"}
            self._update(job_id, finished_at=now(), **changes)
            del work  # 等待下一个任务时不留着病历
