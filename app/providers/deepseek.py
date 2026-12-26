"""DeepSeek 实现。只有这里可以导入 openai。"""
from openai import OpenAI, OpenAIError

from app.core.config import Settings
from app.providers.base import Completion, ProviderError


class DeepSeekProvider:
    def __init__(self, settings: Settings):
        if not settings.api_key:
            raise ProviderError("未找到 DEEPSEEK_API_KEY，请复制 .env.example 为 .env 并填入。")
        self.model = settings.model
        # SDK 自带退避重试，只针对断网、超时、限流和服务端错误
        self.client = OpenAI(api_key=settings.api_key, base_url=settings.base_url,
                             timeout=settings.timeout_seconds, max_retries=settings.max_retries)

    def complete(self, system: str, user: str) -> Completion:
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                response_format={"type": "json_object"},
                temperature=0,
            )
        except OpenAIError as error:
            raise ProviderError(f"调用 DeepSeek 失败（{type(error).__name__}）") from error
        choice = response.choices[0]
        return Completion(
            text=choice.message.content or "",
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            truncated=choice.finish_reason == "length",
        )
