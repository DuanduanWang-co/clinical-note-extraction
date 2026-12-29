"""DeepSeek implementation. The only place allowed to import openai."""
from openai import OpenAI, OpenAIError

from app.core.config import Settings
from app.providers.base import Completion, ProviderError


class DeepSeekProvider:
    def __init__(self, settings: Settings):
        if not settings.api_key:
            raise ProviderError("DEEPSEEK_API_KEY not found. Copy .env.example to .env and fill it in.")
        self.model = settings.model
        # The SDK retries with backoff, only on network errors, timeouts, rate limits and server errors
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
            raise ProviderError(f"DeepSeek call failed ({type(error).__name__})") from error
        choice = response.choices[0]
        return Completion(
            text=choice.message.content or "",
            prompt_tokens=response.usage.prompt_tokens,
            completion_tokens=response.usage.completion_tokens,
            truncated=choice.finish_reason == "length",
        )
