import contextlib
import io
import itertools
import json
import unittest
from pathlib import Path

from joinforecast import InputError, Profile
from joinforecast.__main__ import main
from joinforecast.compare import compare


def profile(count, key=("synthetic",), columns=("id",)):
    return Profile({key: count} if count else {}, count, count if None in key else 0, columns)


class InnerDeltaTests(unittest.TestCase):
    def test_exhaustive_small_counts_against_materialized_pairs(self):
        key = ("synthetic",)
        for bl, br, cl, cr in itertools.product(range(5), repeat=4):
            inputs = [profile(n) for n in (bl, br, cl, cr)]

            def pair_count(left, right):
                return len(list(itertools.product(range(left), range(right))))

            baseline = pair_count(bl, br)
            candidate = pair_count(cl, cr)
            if not (baseline or candidate):
                with self.assertRaisesRegex(InputError, "match in at least one"):
                    compare(*inputs, explain_inner_key=key)
                continue
            left_only = pair_count(cl, br) - baseline
            right_only = pair_count(bl, cr) - baseline
            expected = {
                "key": list(key),
                "baseline": {"left_count": bl, "right_count": br, "inner_rows": baseline},
                "candidate": {"left_count": cl, "right_count": cr, "inner_rows": candidate},
                "left_change_at_baseline_right": left_only,
                "right_change_at_baseline_left": right_only,
                "joint_interaction": candidate - baseline - left_only - right_only,
                "net_inner_rows": candidate - baseline,
            }
            # Keep the target visible in the existing report whenever its contribution changed.
            legacy = compare(*inputs, top=1)
            result = compare(*inputs, top=1, explain_inner_key=key)
            self.assertEqual(result.pop("inner_delta_explanation"), expected)
            self.assertEqual(result, legacy)
            self.assertEqual(result["joins"]["inner"]["net"], expected["net_inner_rows"])
            if candidate != baseline:
                self.assertEqual(
                    result["top_changes"][0]["net"]["inner"], expected["net_inner_rows"]
                )

    def test_exact_selection_with_other_keys_and_zero_net(self):
        wanted, other = ("001", " synthetic"), ("1", "synthetic")
        inputs = []
        for target_count, other_count, names in zip(
            (2, 6, 3, 4), (2, 3, 7, 8), (("a", "b"), ("x", "y")) * 2
        ):
            inputs.append(
                Profile(
                    {wanted: target_count, other: other_count}, target_count + other_count, 0, names
                )
            )
        report = compare(*inputs, top=1, explain_inner_key=list(wanted))
        self.assertEqual(report["top_changes"][0]["key"], list(other))
        self.assertEqual(report["joins"]["inner"]["net"], 50)
        row = report["inner_delta_explanation"]
        self.assertEqual(row["key"], list(wanted))
        self.assertEqual(
            [
                row[name]
                for name in (
                    "left_change_at_baseline_right",
                    "right_change_at_baseline_left",
                    "joint_interaction",
                    "net_inner_rows",
                )
            ],
            [6, -4, -2, 0],
        )

    def test_composite_null_policy_and_large_exact_counts(self):
        key = (None, "synthetic")
        n = 10**45 + 7
        inputs = [profile(c, key, ("a", "b")) for c in (n, n, n + 2, n - 1)]
        with self.assertRaisesRegex(InputError, "selected null policy"):
            compare(*inputs, explain_inner_key=key)
        row = compare(*inputs, nulls="match", explain_inner_key=key)["inner_delta_explanation"]
        self.assertEqual(row["left_change_at_baseline_right"], 2 * n)
        self.assertEqual(row["right_change_at_baseline_left"], -n)
        self.assertEqual(row["joint_interaction"], -2)
        self.assertEqual(row["net_inner_rows"], n - 2)

    def test_bad_selector_or_profile(self):
        p = profile(2)
        for selector in ("synthetic", [], [1], [True], [[]], ["a", "b"], {}, False):
            with self.assertRaisesRegex(InputError, "one string or null"):
                compare(p, p, p, p, explain_inner_key=selector)
        invalid = Profile({("other",): 4}, 5, 0, ("id",))
        with self.assertRaisesRegex(InputError, "totals do not match"):
            compare(p, p, invalid, p, explain_inner_key=["synthetic"])
        with self.assertRaisesRegex(InputError, "match in at least one"):
            compare(p, p, p, p, explain_inner_key=["not present"])

    def test_cli_opt_in_and_sqlite_parity(self):
        root = Path(__file__).resolve().parents[1] / "examples" / "drift"
        args = [
            str(root / "candidate-left.csv"),
            str(root / "candidate-right.csv"),
            "--left-key",
            "id",
            "--top",
            "0",
        ]
        baselines = [
            "--baseline-left",
            str(root / "baseline-left.csv"),
            "--baseline-right",
            str(root / "baseline-right.csv"),
        ]
        selector = ["--explain-inner-key", '["old"]']

        def run(arguments):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(arguments)
            return code, out.getvalue(), err.getvalue()

        code, result, err = run(args + baselines + selector)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            (code, result, err), run(args + baselines + selector + ["--storage", "sqlite"])
        )
        response = json.loads(result)
        row = response["comparison"].pop("inner_delta_explanation")
        self.assertEqual(row["key"], ["old"])
        self.assertEqual(
            [
                row[name]
                for name in (
                    "left_change_at_baseline_right",
                    "right_change_at_baseline_left",
                    "joint_interaction",
                    "net_inner_rows",
                )
            ],
            [-12, -12, 12, -12],
        )
        self.assertEqual(response, json.loads(run(args + baselines)[1]))
        for flags in (
            selector,
            baselines + selector * 2,
            baselines + [selector[0], "null"],
            baselines + [selector[0], "[]"],
            baselines + [selector[0], "[NaN]"],
            baselines + [selector[0], "["],
            baselines + [selector[0], '["missing"]'],
            baselines + [selector[0], "[null]"],
        ):
            failed, output, message = run(args + flags)
            self.assertEqual((failed, output), (2, ""))
            self.assertTrue(message.startswith("joinforecast: "))
