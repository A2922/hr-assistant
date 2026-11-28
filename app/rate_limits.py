import math
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelQuota:
    requests_per_minute: int
    tokens_per_minute: int
    requests_per_day: int


class ModelDailyLimitExceeded(RuntimeError):
    def __init__(self, model, retry_after):
        self.retry_after = max(1, math.ceil(retry_after))
        super().__init__(
            f"Daily request limit reached for Gemini model {model}; "
            f"try again in {math.ceil(retry_after)} seconds."
        )


class ModelNotEnabledError(RuntimeError):
    pass


# Free-tier limits shown for the project's Gemini API models.
MODEL_QUOTAS = {
    "gemini-3.5-flash-lite": ModelQuota(15, 250_000, 500),
    "gemini-3.6-flash": ModelQuota(5, 250_000, 20),
    "gemini-3.8-flash": ModelQuota(5, 250_000, 20),
    "gemini-4-hydrogen": ModelQuota(5, 250_000, 20),
    "gemini-4-neon": ModelQuota(0, 0, 0),
    "gemini-embedding-001": ModelQuota(100, 30_000, 1_000),
}

_MODEL_ALIASES = {
    "gemini 3.5 flash lite": "gemini-3.5-flash-lite",
    "gemini 3.6 flash": "gemini-3.6-flash",
    "gemini 3.8 flash": "gemini-3.8-flash",
    "gemini 4 hydrogen": "gemini-4-hydrogen",
    "gemini 4 neon": "gemini-4-neon",
    "gemini embedding 1": "gemini-embedding-001",
}

_MINUTE = 60
_DAY = 24 * 60 * 60


def normalize_model_name(model):
    name = str(model or "").strip().removeprefix("models/")
    return _MODEL_ALIASES.get(name.casefold(), name)


def estimate_tokens(value):
    """Estimate token use from serialized request data for local TPM throttling."""
    return max(1, math.ceil(len(str(value).encode("utf-8")) / 4))


class ModelRateLimiter:
    def __init__(self, quotas=None, clock=time.monotonic):
        self.quotas = MODEL_QUOTAS if quotas is None else quotas
        self._clock = clock
        self._events = defaultdict(deque)
        self._condition = threading.Condition()

    def _quota(self, model):
        model_name = normalize_model_name(model)
        try:
            quota = self.quotas[model_name]
        except KeyError as exc:
            raise ValueError(
                f"No rate limits configured for Gemini model {model_name!r}; "
                "add its RPM, TPM, and RPD limits to app/rate_limits.py."
            ) from exc
        if min(
            quota.requests_per_minute,
            quota.tokens_per_minute,
            quota.requests_per_day,
        ) <= 0:
            raise ModelNotEnabledError(
                f"Gemini model {model_name!r} has no available quota for this project. "
                "Choose a model with positive RPM, TPM, and RPD limits."
            )
        return quota

    @staticmethod
    def _validate_tokens(quota, estimated_tokens):
        if estimated_tokens < 0:
            raise ValueError("estimated_tokens must be non-negative")
        if estimated_tokens > quota.tokens_per_minute:
            raise ValueError(
                f"Request estimate ({estimated_tokens} tokens) exceeds the model's "
                f"TPM limit ({quota.tokens_per_minute})."
            )

    def _prune(self, events, now):
        while events and now - events[0][0] >= _DAY:
            events.popleft()

    def _can_acquire(self, model, quota, estimated_tokens, now):
        events = self._events[model]
        self._prune(events, now)
        recent = [event for event in events if now - event[0] < _MINUTE]
        if len(events) >= quota.requests_per_day:
            return False
        if len(recent) >= quota.requests_per_minute:
            return False
        if sum(event[1] for event in recent) + estimated_tokens > quota.tokens_per_minute:
            return False
        events.append((now, estimated_tokens))
        return True

    def try_acquire(self, model, estimated_tokens=0):
        """Record a request if it fits all model windows; return whether it was admitted."""
        quota = self._quota(model)
        self._validate_tokens(quota, estimated_tokens)
        model_name = normalize_model_name(model)
        with self._condition:
            return self._can_acquire(
                model_name, quota, estimated_tokens, self._clock()
            )

    def _retry_delay(self, model, quota, estimated_tokens, now):
        events = self._events[model]
        self._prune(events, now)
        recent = [event for event in events if now - event[0] < _MINUTE]
        deadlines = []

        if len(events) >= quota.requests_per_day:
            deadlines.append(events[0][0] + _DAY)
        if len(recent) >= quota.requests_per_minute:
            deadlines.append(recent[0][0] + _MINUTE)
        recent_tokens = sum(event[1] for event in recent)
        if recent_tokens + estimated_tokens > quota.tokens_per_minute:
            tokens_to_expire = recent_tokens + estimated_tokens - quota.tokens_per_minute
            for timestamp, tokens in recent:
                tokens_to_expire -= tokens
                if tokens_to_expire <= 0:
                    deadlines.append(timestamp + _MINUTE)
                    break

        if not deadlines:
            return 0.01
        return max(0.01, min(deadlines) - now)

    def acquire(self, model, estimated_tokens=0):
        """Wait until a request fits the model's rolling RPM, TPM, and RPD limits."""
        quota = self._quota(model)
        self._validate_tokens(quota, estimated_tokens)
        model_name = normalize_model_name(model)
        with self._condition:
            while True:
                now = self._clock()
                events = self._events[model_name]
                self._prune(events, now)
                if len(events) >= quota.requests_per_day:
                    raise ModelDailyLimitExceeded(
                        model_name, events[0][0] + _DAY - now
                    )
                if self._can_acquire(model_name, quota, estimated_tokens, now):
                    return
                self._condition.wait(
                    self._retry_delay(model_name, quota, estimated_tokens, now)
                )


model_rate_limiter = ModelRateLimiter()
