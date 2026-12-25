import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from router import fallback
from router.fallback import AllProvidersFailedError, call_llm
from router.usage import load_usage


class FakeProviderError(Exception):
    pass


class OtherFakeProviderError(Exception):
    pass


def _ok(prompt: str) -> str:
    return f"ok: {prompt}"


def _fail(prompt: str) -> str:
    raise FakeProviderError("일부러 실패")


class UsageIsolatedTestCase(unittest.TestCase):
    """call_llm()이 record_success/record_failure로 실제 ~/.mogrid/usage.json을
    건드리지 않도록, 매 테스트를 임시 파일로 격리한다."""

    def setUp(self):
        self._usage_tmpdir = tempfile.TemporaryDirectory()
        self._usage_patch = patch(
            "router.usage.USAGE_FILE", os.path.join(self._usage_tmpdir.name, "usage.json")
        )
        self._usage_patch.start()

    def tearDown(self):
        self._usage_patch.stop()
        self._usage_tmpdir.cleanup()


class CallLlmTests(UsageIsolatedTestCase):
    def setUp(self):
        super().setUp()
        fallback._reset_rotation()

    @patch(
        "router.fallback.PROVIDERS",
        [("fake", _ok, FakeProviderError)],
    )
    def test_first_provider_success_returns_immediately(self):
        self.assertEqual(call_llm("안녕"), "ok: 안녕")

    @patch(
        "router.fallback.PROVIDERS",
        [("fake1", _fail, FakeProviderError), ("fake2", _ok, OtherFakeProviderError)],
    )
    def test_falls_back_to_next_provider_on_failure(self):
        self.assertEqual(call_llm("안녕"), "ok: 안녕")

    @patch(
        "router.fallback.PROVIDERS",
        [("fake1", _fail, FakeProviderError), ("fake2", _fail, FakeProviderError)],
    )
    def test_all_providers_failing_raises_all_providers_failed(self):
        with self.assertRaises(AllProvidersFailedError) as ctx:
            call_llm("안녕")
        self.assertIn("fake1", str(ctx.exception))
        self.assertIn("fake2", str(ctx.exception))

    @patch(
        "router.fallback.PROVIDERS",
        [("fake1", _fail, FakeProviderError), ("fake2", _ok, OtherFakeProviderError)],
    )
    def test_recoverable_provider_failure_prints_nothing(self):
        def _fail_long(prompt: str) -> str:
            raise FakeProviderError("x" * 5000)

        with patch("router.fallback.PROVIDERS", [("fake1", _fail_long, FakeProviderError), ("fake2", _ok, OtherFakeProviderError)]):
            buf = io.StringIO()
            with redirect_stdout(buf):
                call_llm("안녕")
        # 폴백으로 복구되는 실패는 정상 동작의 일부라 화면에 아무것도 남기지 않는다
        self.assertEqual(buf.getvalue(), "")

    @patch(
        "router.fallback.PROVIDERS",
        [("fake1", _fail, FakeProviderError), ("fake2", _ok, OtherFakeProviderError)],
    )
    def test_silent_failure_is_still_recorded_in_usage(self):
        with redirect_stdout(io.StringIO()):
            call_llm("안녕")
        record = load_usage()["fake1"]
        self.assertEqual(record["total_fail"], 1)
        self.assertEqual(record["last_error"], "일부러 실패")

    @patch(
        "router.fallback.PROVIDERS",
        [("fake1", _fail, FakeProviderError), ("fake2", _fail, FakeProviderError)],
    )
    def test_all_failing_keeps_full_untruncated_detail_in_exception(self):
        long_message = "y" * 5000

        def _fail_long(prompt: str) -> str:
            raise FakeProviderError(long_message)

        with patch(
            "router.fallback.PROVIDERS",
            [("fake1", _fail_long, FakeProviderError), ("fake2", _fail_long, FakeProviderError)],
        ):
            with redirect_stdout(io.StringIO()):
                with self.assertRaises(AllProvidersFailedError) as ctx:
                    call_llm("안녕")
        # 전부 실패했을 때 던지는 예외에는 잘리지 않은 전체 메시지가 남아있어야
        # 나중에 진짜 원인을 디버깅할 수 있다.
        self.assertIn(long_message, str(ctx.exception))

    def test_second_provider_not_called_when_first_succeeds(self):
        second_calls = []

        def tracked_ok(prompt: str) -> str:
            second_calls.append(prompt)
            return "ok"

        with patch(
            "router.fallback.PROVIDERS",
            [("fake1", _ok, FakeProviderError), ("fake2", tracked_ok, OtherFakeProviderError)],
        ):
            call_llm("안녕")
        self.assertEqual(second_calls, [])


class RotationTests(UsageIsolatedTestCase):
    def setUp(self):
        super().setUp()
        fallback._reset_rotation()

    def tearDown(self):
        fallback._reset_rotation()
        super().tearDown()

    def test_starting_provider_rotates_across_calls(self):
        calls = []

        def make_fn(name):
            def fn(prompt: str) -> str:
                calls.append(name)
                return f"{name}-ok"

            return fn

        providers = [
            ("p1", make_fn("p1"), FakeProviderError),
            ("p2", make_fn("p2"), FakeProviderError),
            ("p3", make_fn("p3"), FakeProviderError),
        ]
        with patch("router.fallback.PROVIDERS", providers):
            for _ in range(4):
                call_llm("안녕")

        self.assertEqual(calls, ["p1", "p2", "p3", "p1"])

    def test_rotation_still_wraps_around_to_earlier_providers_on_failure(self):
        calls = []

        def tracked_fail(name):
            def fn(prompt: str) -> str:
                calls.append(name)
                raise FakeProviderError("일부러 실패")

            return fn

        def tracked_ok(name):
            def fn(prompt: str) -> str:
                calls.append(name)
                return f"{name}-ok"

            return fn

        providers = [
            ("p1", tracked_ok("p1"), FakeProviderError),
            ("p2", tracked_fail("p2"), FakeProviderError),
            ("p3", tracked_fail("p3"), FakeProviderError),
        ]
        with patch("router.fallback.PROVIDERS", providers):
            fallback._rotation = 1  # start=p2 이번 호출부터
            result = call_llm("안녕")

        # p2(fail) -> p3(fail) -> 앞으로 돌아가 p1(성공) 순서로 전부 시도돼야 한다
        self.assertEqual(calls, ["p2", "p3", "p1"])
        self.assertEqual(result, "p1-ok")


class RotationExclusionTests(UsageIsolatedTestCase):
    """무료 자원이 먼저 시도되고, 계정 기반 CLI가 그 뒤를 잇는다."""

    def setUp(self):
        super().setUp()
        fallback._reset_rotation()

    def tearDown(self):
        fallback._reset_rotation()
        super().tearDown()

    def _providers(self, calls):
        def make_fn(name):
            def fn(prompt: str) -> str:
                calls.append(name)
                return f"{name}-ok"

            return fn

        return [
            ("free1", make_fn("free1"), FakeProviderError),
            ("codex", make_fn("codex"), FakeProviderError),
            ("free2", make_fn("free2"), FakeProviderError),
        ]

    def test_excluded_provider_is_never_the_starting_point(self):
        calls = []
        with patch("router.fallback.PROVIDERS", self._providers(calls)):
            for _ in range(6):
                call_llm("안녕")
        # 매 호출이 첫 provider에서 성공하므로, 기록된 이름이 곧 그 호출의 1순위다
        self.assertNotIn("codex", calls)
        self.assertEqual(calls, ["free1", "free2"] * 3)

    def test_rotation_wraps_to_free_provider_before_account_provider(self):
        calls = []
        free1, codex, _ = self._providers(calls)

        def fail(prompt: str) -> str:
            calls.append("free2")
            raise FakeProviderError("일부러 실패")

        providers = [free1, ("free2", fail, FakeProviderError), codex]
        fallback._rotation = 1
        with patch("router.fallback.PROVIDERS", providers):
            result = call_llm("안녕")
        self.assertEqual(calls, ["free2", "free1"])
        self.assertEqual(result, "free1-ok")

    def test_account_provider_is_reached_after_all_free_providers_fail(self):
        calls = []
        providers = self._providers(calls)

        def fail(name):
            def call(prompt):
                calls.append(name)
                raise FakeProviderError("일부러 실패")
            return call

        providers[0] = ("free1", fail("free1"), FakeProviderError)
        providers[2] = ("free2", fail("free2"), FakeProviderError)
        with patch("router.fallback.PROVIDERS", providers):
            result = call_llm("안녕")
        self.assertEqual(calls, ["free1", "free2", "codex"])
        self.assertEqual(result, "codex-ok")

    def test_all_providers_excluded_falls_back_to_full_rotation(self):
        calls = []

        def make_fn(name):
            def fn(prompt: str) -> str:
                calls.append(name)
                return f"{name}-ok"

            return fn

        with patch("router.fallback.ACCOUNT_PROVIDERS", {"a", "b"}):
            with patch(
                "router.fallback.PROVIDERS",
                [("a", make_fn("a"), FakeProviderError), ("b", make_fn("b"), FakeProviderError)],
            ):
                for _ in range(2):
                    call_llm("안녕")
        self.assertEqual(calls, ["a", "b"])


if __name__ == "__main__":
    unittest.main()


class CircuitBreakerTests(UsageIsolatedTestCase):
    def setUp(self):
        super().setUp()
        fallback._reset_rotation()

    def _calls(self):
        order = []

        def make(name, ok):
            def fn(prompt):
                order.append(name)
                if not ok:
                    raise FakeProviderError("실패")
                return "ok"

            return fn

        return order, make

    def test_repeatedly_failing_provider_is_demoted_to_the_end(self):
        order, make = self._calls()
        providers = [
            ("bad", make("bad", False), FakeProviderError),
            ("good", make("good", True), FakeProviderError),
        ]
        with patch("router.fallback.PROVIDERS", providers):
            for _ in range(3):
                fallback._reset_rotation()
                call_llm("x")
            order.clear()
            fallback._reset_rotation()
            call_llm("x")
        # 임계값에 닿은 뒤에는 bad를 건너뛰고 good이 바로 응답한다.
        self.assertEqual(order, ["good"])

    def test_demoted_provider_is_still_tried_as_last_resort(self):
        order, make = self._calls()
        providers = [
            ("bad1", make("bad1", False), FakeProviderError),
            ("bad2", make("bad2", False), FakeProviderError),
        ]
        with patch("router.fallback.PROVIDERS", providers):
            for _ in range(3):
                with self.assertRaises(AllProvidersFailedError):
                    call_llm("x")
            order.clear()
            with self.assertRaises(AllProvidersFailedError):
                call_llm("x")
        self.assertEqual(sorted(order), ["bad1", "bad2"])

    def test_success_resets_the_streak(self):
        from router.usage import is_tripped, record_failure, record_success

        for _ in range(2):
            record_failure("p", "e")
        record_success("p")
        record_failure("p", "e")
        self.assertFalse(is_tripped(load_usage()["p"]))

    def test_trip_expires_after_cooldown(self):
        from datetime import datetime, timedelta

        from router.usage import COOLDOWN_SECONDS, TRIP_THRESHOLD, is_tripped

        record = {"consecutive_fail": TRIP_THRESHOLD, "last_failed": "2026-01-01T00:00:00"}
        failed_at = datetime.fromisoformat(record["last_failed"])
        self.assertTrue(is_tripped(record, failed_at + timedelta(seconds=COOLDOWN_SECONDS - 1)))
        self.assertFalse(is_tripped(record, failed_at + timedelta(seconds=COOLDOWN_SECONDS + 1)))

    def test_legacy_record_without_counter_is_not_tripped(self):
        from router.usage import is_tripped

        self.assertFalse(is_tripped({"total_fail": 50, "last_failed": "2026-10-05T00:00:00"}))
        self.assertFalse(is_tripped(None))
