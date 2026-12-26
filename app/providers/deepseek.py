"""DeepSeek 实现。只有这里可以导入 openai。"""
from openai import OpenAI

from app.core.config import Settings
from app.providers.base import Completion, ProviderError


class DeepSeekProvider:
    def __init__(self, settings: Settings):
        if not settings.api_key:
            raise ProviderError("未找到 DEEPSEEK_API_KEY，请复制 .env.example 为 .env 并填入。")
        self.model = settings.model
        self.client = OpenAI(api_key=settings.api_key, base_url=settings.base_url,
                             timeout=settings.timeout_seconds, max_retries=0)

    def complete(self, system: str, user: str) -> Completion:
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            response_format={"type": "json_object"},
            temperature=0,
        )
        content = response.choices[0].message.content
        if not content:
            raise ProviderError("模型返回了空内容，请重试。")
        return Completion(content, response.usage.prompt_tokens, response.usage.completion_tokens)
