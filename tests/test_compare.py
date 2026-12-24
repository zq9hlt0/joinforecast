import contextlib
import io
import json
import random
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from joinforecast import InputError, Profile
from joinforecast.__main__ import main
from joinforecast.compare import compare


def make(keys, columns=("a", "b")):
    return Profile(Counter(keys), len(keys), sum(None in key for key in keys), columns)


def materialize(left, right, nulls):
    """Enumerate the pairs and anti-joins, independently of the frequency algorithm."""
    outputs = {
        name: Counter() for name in ("inner", "left", "right", "full", "left_anti", "right_anti")
    }
    matched_l, matched_r = set(), set()
    for i, lk in enumerate(left):
        for j, rk in enumerate(right):
            if lk == rk and (nulls == "match" or None not in lk):
                matched_l.add(i)
                matched_r.add(j)
                for name in ("inner", "left", "right", "full"):
                    outputs[name][lk] += 1
    for keys, matched, name in ((left, matched_l, "left"), (right, matched_r, "right")):
        for index, key in enumerate(keys):
            if index not in matched:
                for view in (name, name + "_anti", "full"):
                    outputs[view][key] += 1
    return outputs


class CompareTests(unittest.TestCase):
    def test_zero_net_can_hide_opposing_changes(self):
        x, y = ("a", "b"), ("c", "d")
        report = compare(make([x] * 4), make([x] * 3), make([y] * 3), make([y] * 4), top=2)
        self.assertEqual(
            report["joins"]["inner"],
            {"baseline": 12, "candidate": 12, "net": 0, "increase": 12, "decrease": 12},
        )
        self.assertEqual(report["changed_frequency_groups"], 2)
        self.assertEqual([row["key"] for row in report["top_changes"]], [list(x), list(y)])
        self.assertEqual([row["net"]["inner"] for row in report["top_changes"]], [-12, 12])

    def test_seeded_materialized_oracle(self):
        rng = random.Random(3419)
        domain = [("a", "a"), ("b", "b"), ("", "b"), (None, "a"), ("a", None), ("a|", "b")]
        for _ in range(200):
            rows = [rng.choices(domain, k=rng.randrange(16)) for _ in range(4)]
            for policy in ("never", "match"):
                with self.subTest(rows=rows, policy=policy):
                    keys = list(dict.fromkeys(key for part in rows for key in part))
                    b, c = materialize(*rows[:2], policy), materialize(*rows[2:], policy)
                    q = compare(*(make(part) for part in rows), nulls=policy, top=2)
                    info = {}
                    for key in keys:
                        info[key] = {name: c[name][key] - b[name][key] for name in b}
                    for name, snap in q["joins"].items():
                        ds = [info[key][name] for key in keys]
                        self.assertEqual(
                            snap,
                            {
                                "baseline": sum(b[name].values()),
                                "candidate": sum(c[name].values()),
                                "net": sum(ds),
                                "increase": sum(max(d, 0) for d in ds),
                                "decrease": sum(max(-d, 0) for d in ds),
                            },
                        )
                    ranking = sorted(keys, key=lambda k: -max(map(abs, info[k].values())))
                    expected = [k for k in ranking if any(info[k].values())][:2]
                    self.assertEqual([tuple(r["key"]) for r in q["top_changes"]], expected)
                    for r in q["top_changes"]:
                        k = tuple(r["key"])
                        self.assertEqual(r["net"], info[k])
                        self.assertEqual(
                            r["baseline"], {"left": rows[0].count(k), "right": rows[1].count(k)}
                        )
                        self.assertEqual(
                            r["candidate"], {"left": rows[2].count(k), "right": rows[3].count(k)}
                        )

    def test_zero_output_delta_with_changed_frequencies(self):
        k = ("a", "a")
        q = compare(make([k]), make([k] * 4), make([k] * 2), make([k] * 2), top=3)
        self.assertEqual(q["changed_frequency_groups"], 1)
        self.assertEqual(q["changed_contribution_groups"], 0)
        self.assertEqual(q["top_changes"], [])
        self.assertTrue(all(info["net"] == 0 for info in q["joins"].values()))

    def test_very_large_counts_use_exact_arithmetic(self):
        key = ("large", "synthetic")
        n = 10**40 + 7
        big = Profile({key: n}, n, 0, ("a", "b"))
        after = Profile({key: n + 1}, n + 1, 0, ("a", "b"))
        got = compare(big, big, big, after, top=1)
        self.assertEqual(
            got["joins"]["inner"],
            {
                "baseline": n * n,
                "candidate": n * (n + 1),
                "net": n,
                "increase": n,
                "decrease": 0,
            },
        )
        self.assertEqual(got["top_changes"][0]["net"]["full"], n)

    def test_validation_checks_all_inputs_and_matching_semantics(self):
        old = make([])
        bad_profiles = [
            Profile({("a", "b"): 1}, 0, 0, ("a", "b")),
            make([], ("b", "a")),
            make([], ("a",)),
        ]
        for bad in bad_profiles:
            for at in range(4):
                inputs = [old] * 4
                inputs[at] = bad
                with self.assertRaises(InputError):
                    compare(*inputs)
        for top in (True, -1, "2", 1.0, None):
            with self.assertRaises(InputError):
                compare(old, old, old, old, top=top)
        with self.assertRaises(InputError):
            compare(old, old, old, old, nulls="unknown")

    def test_cli_parity_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            inputs = [Path(tmp, str(i) + ".csv") for i in range(4)]
            for path, name, values in zip(
                inputs, ("a", "b", "a", "b"), ("X\nX\n", "X\n\n", "Y\n", "Y\nY\n")
            ):
                path.write_text(
                    name + ",other\n" + "".join(v + ",p\n" for v in values.splitlines()),
                    encoding="utf-8",
                )
            args = [
                *map(str, inputs[2:]),
                "--left-key",
                "a",
                "--left-key",
                "other",
                "--right-key",
                "b",
                "--right-key",
                "other",
            ]
            base = ["--baseline-left", str(inputs[0]), "--baseline-right", str(inputs[1])]

            def run(extra):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = main(args + extra)
                return code, out.getvalue(), err.getvalue()

            plain, drift = run(["--top", "0"]), run(base + ["--top", "0"])
            self.assertEqual(drift[0], 0, drift[2])
            self.assertEqual(
                drift, run(base + ["--top", "0", "--storage", "sqlite", "--temp-dir", tmp])
            )
            self.assertEqual(sorted(Path(tmp).iterdir()), inputs)
            payload = json.loads(drift[1])
            details = payload.pop("comparison")
            self.assertEqual(payload, json.loads(plain[1]))
            self.assertEqual(details["top_changes"], [])
            disclosed = run(base + ["--top", "0", "--comparison-top", "2"])
            self.assertEqual(disclosed[0], 0, disclosed[2])
            self.assertEqual(
                disclosed,
                run(
                    base
                    + [
                        "--top",
                        "0",
                        "--comparison-top",
                        "2",
                        "--storage",
                        "sqlite",
                        "--temp-dir",
                        tmp,
                    ]
                ),
            )
            top = json.loads(disclosed[1])["comparison"]["top_changes"]
            self.assertEqual([row["key"] for row in top], [["X", "p"], ["Y", "p"]])
            self.assertEqual(
                {name: data["candidate"] for name, data in details["joins"].items()},
                payload["predicted_rows"],
            )
            self.assertEqual(run(base + ["--expect", "many-to-one"])[0], 1)
            for broken in (base[:2], ["--comparison-top", "1"], base + ["--comparison-top", "-1"]):
                self.assertEqual(run(broken)[:2], (2, ""))
            inputs[0].write_text("a,other\nragged\n", encoding="utf-8")
            self.assertEqual(run(base)[:2], (2, ""))
            self.assertEqual(run(base + ["--storage", "sqlite", "--temp-dir", tmp])[:2], (2, ""))
            self.assertEqual(sorted(Path(tmp).iterdir()), inputs)
