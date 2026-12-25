import unittest
from unittest.mock import patch

import requests

from router.http_retry import post_with_retry
from tests.helpers import FakeResponse


@patch("router.http_retry.time.sleep")
@patch("router.http_retry.requests.post")
class HttpRetryTests(unittest.TestCase):
    def test_429_retry_uses_remaining_timeout(self, post, sleep):
        post.side_effect = [
            FakeResponse(429, headers={"Retry-After": "1"}),
            FakeResponse(200),
        ]
        with patch("router.http_retry.time.monotonic", side_effect=[0, 0.25, 1.25]):
            response = post_with_retry("url", headers={}, json={}, timeout=3)

        self.assertEqual(response.status_code, 200)
        sleep.assert_called_once_with(1)
        self.assertEqual([call.kwargs["timeout"] for call in post.call_args_list], [3, 1.75])

    def test_long_missing_or_invalid_retry_after_falls_through(self, post, sleep):
        for headers in ({}, {"Retry-After": "2"}, {"Retry-After": "invalid"}):
            with self.subTest(headers=headers):
                post.reset_mock()
                throttled = FakeResponse(429, headers=headers)
                post.return_value = throttled
                self.assertIs(post_with_retry("url", headers={}, json={}, timeout=3), throttled)
                post.assert_called_once()
        sleep.assert_not_called()

    def test_backoff_cannot_use_up_remaining_timeout(self, post, sleep):
        throttled = FakeResponse(429, headers={"Retry-After": "1"})
        post.return_value = throttled
        with patch("router.http_retry.time.monotonic", side_effect=[0, 2]):
            response = post_with_retry("url", headers={}, json={}, timeout=3)
        self.assertIs(response, throttled)
        post.assert_called_once()
        sleep.assert_not_called()

    def test_timeout_is_not_retried(self, post, sleep):
        post.side_effect = requests.exceptions.Timeout()
        with self.assertRaises(requests.exceptions.Timeout):
            post_with_retry("url", headers={}, json={}, timeout=3)
        post.assert_called_once()
        sleep.assert_not_called()

    def test_groq_tool_error_and_rate_limit_share_one_retry(self, post, sleep):
        post.side_effect = [
            FakeResponse(400, text="tool_use_failed"),
            FakeResponse(429, headers={"Retry-After": "0"}),
        ]
        response = post_with_retry("url", headers={}, json={}, timeout=3, retry_tool_use=True)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(post.call_count, 2)
        sleep.assert_not_called()
