"""HTTP 接口。启动：python -m uvicorn app.api.main:create_app --factory

还没有鉴权，只能在本机使用，不要加 --host 对外开放。
"""
from functools import partial

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.models import ExtractionRequest, JobOut
from app.core.config import load_settings
from app.core.prompts import CURRENT, load_prompts
from app.providers.base import Provider
from app.providers.deepseek import DeepSeekProvider
from app.services.jobs import Jobs, QueueFull
from app.workflows.extraction import run_agent


def create_app(provider: Provider | None = None, jobs: Jobs | None = None) -> FastAPI:
    # 启动时就创建，缺少密钥或提示词文件会立即报错
    provider = provider or DeepSeekProvider(load_settings())
    jobs = jobs or Jobs()
    prompts = {language: load_prompts(*names) for language, names in CURRENT.items()}
    app = FastAPI(title="病历结构化抽取", version="0.1.0",
                  description="仅供学习演示，不用于临床决策。请勿提交真实患者数据。")

    @app.exception_handler(RequestValidationError)
    def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        # 默认的报错会带上提交的内容，这里去掉，避免病历进入调用方的日志
        details = [{"loc": d["loc"], "msg": d["msg"], "type": d["type"]} for d in error.errors()]
        return JSONResponse(status_code=422, content={"detail": details})

    @app.get("/health")
    def health() -> dict[str, str]:
        """只说明服务在运行，不检查模型是否可用。"""
        return {"status": "ok"}

    @app.post("/v1/extractions", status_code=202)
    def submit(request: ExtractionRequest, response: Response) -> JobOut:
        """提交病历，立即返回编号，抽取在后台进行。"""
        try:
            job = jobs.submit(partial(run_agent, provider, request.note, prompts[request.language]))
        except QueueFull:
            raise HTTPException(503, "排队的任务太多，请稍后再试", headers={"Retry-After": "60"}) from None
        response.headers["Location"] = f"/v1/extractions/{job.id}"
        return JobOut.build(job)

    @app.get("/v1/extractions/{job_id}")
    def read(job_id: str) -> JobOut:
        """查询进度；完成后包含抽取结果。"""
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "没有这个编号，或结果已过期")
        return JobOut.build(job)

    return app
