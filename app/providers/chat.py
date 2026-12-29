"""Any model with an OpenAI-compatible API. The only place allowed to import openai."""
from openai import APIStatusError, OpenAI, OpenAIError

from app.core.config import ModelConfig, Settings
from app.providers.base import Completion, ProviderError


class ChatProvider:
    def __init__(self, config: ModelConfig, settings: Settings):
        if config.needs_key and not config.api_key:
            where = f"Set {config.key_env} in .env" if config.key_env else "Enter one"
            raise ProviderError(f"No API key for {config.label}. {where}.")
        self.config = config
        self.model = config.model
        self.options = {}
        if config.json_mode:
            self.options["response_format"] = {"type": "json_object"}
        if config.temperature is not None:
            self.options["temperature"] = config.temperature
        # The SDK retries with backoff, only on network errors, timeouts, rate limits and server errors
        self.client = OpenAI(api_key=config.api_key or "none", base_url=config.base_url,
                             timeout=settings.timeout_seconds, max_retries=settings.max_retries)

    def complete(self, system: str, user: str) -> Completion:
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                **self.options,
            )
        except OpenAIError as error:
            raise ProviderError(self._explain(error)) from error
        choice, usage = response.choices[0], response.usage
        return Completion(
            text=unwrap(choice.message.content or ""),
            prompt_tokens=usage.prompt_tokens if usage else 0,
            completion_tokens=usage.completion_tokens if usage else 0,
            truncated=choice.finish_reason == "length",
        )

    def _explain(self, error: OpenAIError) -> str:
        """Never include the SDK's own text: it can contain part of the key."""
        status = error.status_code if isinstance(error, APIStatusError) else None
        # Gemini and Grok answer a wrong key with 400, in formats the SDK does not read
        if status == 401 or (status == 400 and "api key" in error.response.text.lower()):
            return f"{self.config.label} rejected the API key"
        if status == 402:
            return f"The {self.config.label} account has no balance left"
        if status == 404:
            return f"{self.config.label} does not offer the model {self.model} to this account"
        return f"{self.config.label} call failed ({type(error).__name__})"


def unwrap(text: str) -> str:
    """Models without a JSON mode often put the JSON in a Markdown code block."""
    text = text.strip()
    if text.startswith("```") and text.endswith("```") and "\n" in text:
        return text.split("\n", 1)[1].removesuffix("```").strip()
    return text
