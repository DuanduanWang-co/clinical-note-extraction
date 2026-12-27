"""后台任务：提交后立即返回编号，由固定数量的线程依次执行，进度和结果保存在数据库。"""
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
    """等待中的任务太多，暂时不接新任务。"""


class Jobs:
    def __init__(self, provider: Provider, store: Store, workers: int = 2, max_waiting: int = 20):
        self.provider, self.store, self.max_waiting = provider, store, max_waiting
        self.prompts = {language: load_prompts(*names) for language, names in CURRENT.items()}
        self.lock = Lock()
        self.queue: Queue[str] = Queue()

        store.claim()
        # 上次没执行完的不自动重跑：可能已经付过费，由提交的人决定是否重新提交
        store.fail_running("服务中断，任务没有完成，请重新提交")
        for job_id in store.queued():
            self.queue.put(job_id)
        for _ in range(workers):
            # 守护线程：停止服务时不必等一次可能长达几分钟的模型调用
            Thread(target=self._work, daemon=True).start()

    def submit(self, note: str, language: str, owner_id: int) -> Job:
        with self.lock:  # 防止同时提交时超出上限
            if len(self.store.queued()) >= self.max_waiting:
                raise QueueFull
            job_id = self.store.add(note, language, owner_id)
        job = self.store.get(job_id)
        self.queue.put(job_id)
        return job

    def _work(self) -> None:
        while True:
            job_id = self.queue.get()
            try:
                self._run(job_id)
            except Exception as error:  # 数据库写入失败等；线程不能退出，否则后面的任务没人执行
                log_error(job_id, error)

    def _run(self, job_id: str) -> None:
        try:
            job = self.store.get(job_id)
            extract, _, revise = CURRENT[job.language]
            self.store.start(job_id, self.provider.model, {"extract": extract, "revise": revise})
            self.store.succeed(job_id, run_agent(self.provider, job.note, self.prompts[job.language]))
        except ProviderError as error:
            self.store.fail(job_id, str(error))
        except Exception as error:
            log_error(job_id, error)
            self.store.fail(job_id, "内部错误")


def log_error(job_id: str, error: Exception) -> None:
    """只记类型和位置：异常内容里可能带有病历原文。"""
    place = extract_tb(error.__traceback__)[-1]
    logger.error("任务 %s 出错：%s，%s:%s", job_id, type(error).__name__, place.filename, place.lineno)
