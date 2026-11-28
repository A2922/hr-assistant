import unittest

from app.rate_limits import (
    ModelDailyLimitExceeded,
    ModelNotEnabledError,
    ModelQuota,
    ModelRateLimiter,
    normalize_model_name,
)


class FakeClock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class ModelRateLimiterTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.limiter = ModelRateLimiter(
            {"test-model": ModelQuota(2, 10, 3)},
            clock=self.clock,
        )

    def test_enforces_minute_request_and_token_limits(self):
        self.assertTrue(self.limiter.try_acquire("test-model", 5))
        self.assertTrue(self.limiter.try_acquire("test-model", 5))
        self.assertFalse(self.limiter.try_acquire("test-model", 1))

        self.clock.advance(61)
        self.assertTrue(self.limiter.try_acquire("test-model", 10))
        self.assertFalse(self.limiter.try_acquire("test-model", 1))

    def test_enforces_daily_request_limit_after_minute_window_expires(self):
        for _ in range(3):
            self.assertTrue(self.limiter.try_acquire("test-model", 1))
            self.clock.advance(61)

        self.assertFalse(self.limiter.try_acquire("test-model", 1))
        self.clock.advance(24 * 60 * 60)
        self.assertTrue(self.limiter.try_acquire("test-model", 1))

    def test_acquire_fails_fast_when_daily_limit_is_exhausted(self):
        for _ in range(3):
            self.limiter.try_acquire("test-model", 1)
            self.clock.advance(61)

        with self.assertRaises(ModelDailyLimitExceeded) as error:
            self.limiter.acquire("test-model", 1)

        self.assertEqual(error.exception.retry_after, 24 * 60 * 60 - 183)

    def test_rejects_unknown_models_and_single_requests_over_tpm(self):
        with self.assertRaisesRegex(ValueError, "No rate limits configured"):
            self.limiter.try_acquire("unknown-model", 1)
        with self.assertRaisesRegex(ValueError, "exceeds the model's TPM limit"):
            self.limiter.try_acquire("test-model", 11)

    def test_normalizes_console_display_names_for_quota_lookup(self):
        limiter = ModelRateLimiter(clock=self.clock)
        self.assertTrue(limiter.try_acquire("Gemini 3.8 Flash", 1))
        self.assertEqual(normalize_model_name("Gemini 3.8 Flash"), "gemini-3.8-flash")
        self.assertEqual(
            normalize_model_name("models/gemini-embedding-001"),
            "gemini-embedding-001",
        )

    def test_rejects_models_with_zero_project_quota(self):
        limiter = ModelRateLimiter(clock=self.clock)
        with self.assertRaisesRegex(ModelNotEnabledError, "no available quota"):
            limiter.try_acquire("Gemini 4 Neon")


if __name__ == "__main__":
    unittest.main()
