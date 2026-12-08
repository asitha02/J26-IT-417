import logging

from app.core.config import LLM_API_KEY, LLM_MODEL, LLM_PROVIDER

logger = logging.getLogger(__name__)

_GEMINI_FALLBACK_MODELS = ("gemini-3.6-flash", "gemini-3.1-flash-lite")


class LLMConfigurationError(RuntimeError):
    pass


class LLMProviderError(RuntimeError):
    pass


def complete(prompt: str, system: str = "", max_tokens: int = 1500) -> str:
    if (
        not LLM_API_KEY
        or (LLM_API_KEY.startswith("<") and LLM_API_KEY.endswith(">"))
    ):
        raise LLMConfigurationError(
            "LLM_API_KEY is not configured. Replace it with a valid Gemini API key "
            "and restart the backend."
        )
    if not LLM_MODEL:
        raise LLMConfigurationError("LLM_MODEL is not configured.")

    if LLM_PROVIDER == "anthropic":
        import anthropic
        try:
            client = anthropic.Anthropic(api_key=LLM_API_KEY)
            resp = client.messages.create(
                model=LLM_MODEL, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIError as exc:
            logger.exception("Anthropic content generation failed")
            raise LLMProviderError(
                "The Anthropic request failed. Check the configured model, API key, "
                "quota, and network connection."
            ) from exc
        text = next((block.text for block in resp.content if hasattr(block, "text")), "")
        if not text.strip():
            raise LLMProviderError("Anthropic returned no text for this request.")
        return text

    if LLM_PROVIDER == "gemini":
        from google import genai
        from google.genai.errors import APIError
        client = genai.Client(api_key=LLM_API_KEY)
        models = [LLM_MODEL]
        models.extend(model for model in _GEMINI_FALLBACK_MODELS if model != LLM_MODEL)
        resp = None
        for index, model in enumerate(models):
            try:
                resp = client.models.generate_content(
                    model=model, contents=prompt,
                    config={"system_instruction": system},
                )
                break
            except APIError as exc:
                provider_message = exc.message or "No additional details were returned."
                if exc.code == 503 and index < len(models) - 1:
                    logger.warning(
                        "Gemini model %s is overloaded; trying %s",
                        model,
                        models[index + 1],
                    )
                    continue
                logger.exception("Gemini content generation failed for model %s", model)
                if exc.code == 503:
                    raise LLMProviderError(
                        f"Gemini models {', '.join(models)} are currently overloaded. "
                        f"Last error: {provider_message}"
                    ) from exc
                raise LLMProviderError(
                    f"Gemini API error {exc.code} for model {model}: {provider_message}"
                ) from exc

        if resp is None:
            raise LLMProviderError("Gemini returned no response from any configured model.")

        try:
            text = resp.text
        except ValueError as exc:
            raise LLMProviderError("Gemini returned no text for this request.") from exc
        if not text or not text.strip():
            raise LLMProviderError("Gemini returned no text for this request.")
        return text

    raise LLMConfigurationError(f"Unsupported LLM_PROVIDER: {LLM_PROVIDER}")