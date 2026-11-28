import unittest
from unittest.mock import patch

from app import llm
from app.rate_limits import estimate_tokens


class GenerationLimitTests(unittest.TestCase):
    def test_generation_admission_estimates_prompt_and_output_tokens(self):
        contents = "How many days of leave?"
        config = None

        with patch.object(llm.model_rate_limiter, "acquire") as acquire:
            llm._limit_generation(contents, config)

        acquire.assert_called_once_with(
            llm.MODEL,
            estimate_tokens({"contents": contents, "config": config})
            + llm._DEFAULT_OUTPUT_TOKEN_RESERVE,
        )


if __name__ == "__main__":
    unittest.main()
