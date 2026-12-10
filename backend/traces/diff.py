"""Compare two runs step by step and find where they first diverge."""

COMPARED_FIELDS = ("kind", "name", "input", "output", "error")


def diff_runs(steps_a, steps_b):
    rows = []
    first_divergence = None
    for i in range(max(len(steps_a), len(steps_b))):
        a = steps_a[i] if i < len(steps_a) else None
        b = steps_b[i] if i < len(steps_b) else None
        if a is None or b is None:
            changed = ["missing"]
        else:
            changed = [f for f in COMPARED_FIELDS if getattr(a, f) != getattr(b, f)]
        if changed and first_divergence is None:
            first_divergence = i
        rows.append({"position": i, "changed": changed, "a": a, "b": b})
    return first_divergence, rows
