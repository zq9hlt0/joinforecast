"""Compare two exact join forecasts without materializing a join or key union."""

import heapq

from . import InputError, _profile_shape, _validated_items

_JOIN_TYPES = ("inner", "left", "right", "full", "left_anti", "right_anti")


def _contributions(left, right, joinable):
    if joinable and left and right:
        pairs = left * right
        return pairs, pairs, pairs, pairs, 0, 0
    return 0, left, right, left + right, left, right


def _inner_delta_explanation(counts, key, arity, nulls):
    if (
        not isinstance(key, (list, tuple))
        or len(key) != arity
        or any(value is not None and not isinstance(value, str) for value in key)
    ):
        raise InputError("Inner delta key needs one string or null per key column")
    key = tuple(key)
    if nulls == "never" and None in key:
        raise InputError("Inner delta key cannot match under the selected null policy")
    bl, br, cl, cr = (mapping.get(key, 0) for mapping in counts)
    baseline = _contributions(bl, br, True)[0]
    candidate = _contributions(cl, cr, True)[0]
    if not (baseline or candidate):
        raise InputError("Inner delta key must match in at least one snapshot")
    dl, dr = cl - bl, cr - br
    return {
        "key": list(key),
        "baseline": {"left_count": bl, "right_count": br, "inner_rows": baseline},
        "candidate": {"left_count": cl, "right_count": cr, "inner_rows": candidate},
        "left_change_at_baseline_right": dl * br,
        "right_change_at_baseline_left": dr * bl,
        "joint_interaction": dl * dr,
        "net_inner_rows": candidate - baseline,
    }


def compare(
    baseline_left,
    baseline_right,
    candidate_left,
    candidate_right,
    *,
    nulls="never",
    top=0,
    explain_inner_key=None,
):
    """Compare per-key output contributions of two pairs of open, stable Profiles.

    Positive and negative changes are summed separately, before cancellation
    across key groups. ``top`` opts in to disclosure of actual key values.
    ``explain_inner_key`` opts in to one baseline-anchored arithmetic breakdown
    of inner rows for an exact normalized key that matches in either snapshot.
    """
    if nulls not in ("never", "match"):
        raise InputError("nulls must be never or match")
    if isinstance(top, bool) or not isinstance(top, int) or top < 0:
        raise InputError("comparison top must be a nonnegative integer")
    profiles = (baseline_left, baseline_right, candidate_left, candidate_right)
    for profile in profiles:
        _profile_shape(profile)
    if len({len(profile.columns) for profile in profiles}) != 1:
        raise InputError("Comparison key arities differ")
    if any(tuple(old.columns) != tuple(new.columns) for old, new in zip(profiles, profiles[2:])):
        raise InputError("Comparison key columns must match in name and order on each side")
    # Validate all input counts before looking up frequencies in other snapshots.
    for profile in profiles:
        for _ in _validated_items(profile):
            pass

    counts = [profile.counts for profile in profiles]
    explanation = None
    if explain_inner_key is not None:
        explanation = _inner_delta_explanation(
            counts, explain_inner_key, len(baseline_left.columns), nulls
        )
    totals = {
        name: {"baseline": 0, "candidate": 0, "net": 0, "increase": 0, "decrease": 0}
        for name in _JOIN_TYPES
    }
    changed_frequency = changed_contribution = ordinal = 0
    heap = []
    for index, mapping in enumerate(counts):
        earlier = counts[:index]
        for key, first in mapping.items():
            if any(key in prior for prior in earlier):
                continue
            values = (0,) * index + (first,) + tuple(m.get(key, 0) for m in counts[index + 1 :])
            changed_frequency += values[:2] != values[2:]
            joinable = nulls == "match" or None not in key
            before = _contributions(*values[:2], joinable)
            after = _contributions(*values[2:], joinable)
            net = tuple(a - b for b, a in zip(before, after))
            for summary, b, a, delta in zip(totals.values(), before, after, net):
                summary["baseline"] += b
                summary["candidate"] += a
                summary["net"] += delta
                summary["increase"] += max(delta, 0)
                summary["decrease"] += max(-delta, 0)
            if any(net):
                changed_contribution += 1
                if top:
                    # The unique ordinal breaks ties before any key comparisons.
                    entry = (max(map(abs, net)), -ordinal, key, values, net)
                    if len(heap) < top:
                        heapq.heappush(heap, entry)
                    elif entry > heap[0]:
                        heapq.heapreplace(heap, entry)
            ordinal += 1

    report = {
        "nulls": nulls,
        "left_key_columns": list(baseline_left.columns),
        "right_key_columns": list(baseline_right.columns),
        "changed_frequency_groups": changed_frequency,
        "changed_contribution_groups": changed_contribution,
        "joins": totals,
        "top_changes": [
            {
                "key": list(key),
                "baseline": {"left": bl, "right": br},
                "candidate": {"left": cl, "right": cr},
                "net": dict(zip(_JOIN_TYPES, net)),
            }
            for _, _, key, (bl, br, cl, cr), net in sorted(heap, reverse=True)
        ],
    }
    if explanation is not None:
        report["inner_delta_explanation"] = explanation
    return report
