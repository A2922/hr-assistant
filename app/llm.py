import os
import time
import functools

from dotenv import load_dotenv
from google import genai

from app.rate_limits import estimate_tokens, model_rate_limiter, normalize_model_name

load_dotenv()

_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
MODEL = normalize_model_name(os.getenv("GEMINI_MODEL"))
_DEFAULT_OUTPUT_TOKEN_RESERVE = 1024


def retry_on_rate_limit(max_retries=4, base_delay=2):
    """Retry with exponential backoff on 429 (rate limit) and 503 (overloaded)."""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as e:
                    retryable = any(
                        code in str(e)
                        for code in ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE")
                    )
                    if retryable and attempt < max_retries:
                        wait = base_delay * (2 ** attempt)
                        print(f"[retrying] server busy, waiting {wait}s...")
                        time.sleep(wait)
                    else:
                        raise
        return wrapper
    return decorator


@retry_on_rate_limit()
def ask_llm(prompt: str, system: str | None = None) -> str:
    """The ONLY function the rest of the project uses for plain text questions.
    To swap providers later, change this function and generate() below."""
    config = {"system_instruction": system} if system else None
    _limit_generation(contents=prompt, config=config)
    response = _client.models.generate_content(
        model=MODEL,
        contents=prompt,
        config=config,
    )
    return response.text


@retry_on_rate_limit()
def generate(contents, config=None):
    """Raw call used by the agent loop (needs the full response for tool calls)."""
    _limit_generation(contents=contents, config=config)
    return _client.models.generate_content(model=MODEL, contents=contents, config=config)


def _limit_generation(contents, config):
    configured_output_limit = (
        config.get("max_output_tokens")
        if isinstance(config, dict)
        else getattr(config, "max_output_tokens", None)
    )
    output_reserve = configured_output_limit or _DEFAULT_OUTPUT_TOKEN_RESERVE
    model_rate_limiter.acquire(
        MODEL,
        estimate_tokens({"contents": contents, "config": config}) + output_reserve,
    )


if __name__ == "__main__":
    print(ask_llm("Say hello in one short sentence."))
