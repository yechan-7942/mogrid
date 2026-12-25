import unittest

from evals.router_benchmark import run_benchmark


class RouterBenchmarkTests(unittest.TestCase):
    def test_fallback_recovers_timeouts_and_persistent_rate_limits(self):
        results = {
            name: (ok, elapsed, calls)
            for name, ok, elapsed, calls in run_benchmark(use_fallback=True)
        }
        expected = {
            "healthy": (True, 0.05, 1),
            "timeout": (True, 30.05, 2),
            "transient-429": (True, 1.10, 2),
            "persistent-429": (True, 1.15, 3),
            "all-fail": (False, 0.10, 2),
        }
        self.assertEqual(results.keys(), expected.keys())
        for name, (ok, elapsed, calls) in expected.items():
            with self.subTest(scenario=name):
                actual_ok, actual_elapsed, actual_calls = results[name]
                self.assertEqual((actual_ok, actual_calls), (ok, calls))
                self.assertAlmostEqual(actual_elapsed, elapsed)

    def test_compare_with_single_provider(self):
        results = run_benchmark(use_fallback=False)
        self.assertEqual(
            [name for name, ok, _, _ in results if not ok],
            ["timeout", "persistent-429", "all-fail"],
        )
