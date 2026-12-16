"""Score aggregation for the judge's scoring modes (competitive roadmap J6).

Aggregation rules:
- PARTIAL_PER_TEST: sum of passed test points (the historical behaviour).
- BINARY: every test passes -> full score, else 0.
- SUBTASKS: tests sharing a non-empty ``TestCase.subtask`` key pass or fail
  together; a group's points (its first member's points value — members are
  expected to carry equal points) are awarded only when every member passes.
  Ungrouped tests score individually.

``recompute_full_score`` is the TestCase post_save/post_delete signal that
keeps ``Problem.full_score`` cached.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Iterable

from .models import Problem, TestCase

#: A judge outcome row: ``(TestCase, passed)`` or the checker-protocol-v2
#: triple ``(TestCase, passed, fraction)`` (see ``_normalized``).
TestOutcome = tuple[TestCase, bool] | tuple[TestCase, bool, float | None]


def group_tests(
    test_cases: Iterable[TestCase],
) -> tuple[list[TestCase], OrderedDict[str, list[TestCase]]]:
    """Split an ordered test list into (ungrouped, groups) where groups is
    an OrderedDict of subtask key -> list of tests (insertion order)."""
    ungrouped: list[TestCase] = []
    groups: OrderedDict[str, list[TestCase]] = OrderedDict()
    for tc in test_cases:
        if tc.subtask:
            groups.setdefault(tc.subtask, []).append(tc)
        else:
            ungrouped.append(tc)
    return ungrouped, groups


def full_score_for(test_cases: Iterable[TestCase]) -> int:
    """Total denominator for a problem's test list."""
    ungrouped, groups = group_tests(test_cases)
    total = sum(tc.points for tc in ungrouped)
    for members in groups.values():
        total += members[0].points
    return total


def recompute_full_score(
    sender: type[TestCase], instance: TestCase, **kwargs: Any
) -> None:
    """Signal receiver: refresh the owning problem's cached full_score."""
    Problem.objects.filter(pk=instance.problem_id).update(
        full_score=full_score_for(
            TestCase.objects.filter(problem_id=instance.problem_id).order_by(
                "order", "id"
            )
        )
    )


def _normalized(
    test_results: Iterable[TestOutcome],
) -> list[tuple[TestCase, bool, float | None]]:
    """(tc, passed, fraction) triples from 2- or 3-tuples.

    ``fraction`` (checker protocol v2 / J7) is None for plain outcomes
    and a 0..1 float for exit-7 partial awards; it only ever credits
    points, never flips ``passed``.
    """
    out: list[tuple[TestCase, bool, float | None]] = []
    for entry in test_results:
        tc, ok = entry[0], entry[1]
        fraction: float | None = None
        if len(entry) == 3:
            fraction = entry[2]
        if not ok:
            fraction = None  # a failed test never carries partial credit
        elif fraction is not None:
            fraction = min(max(fraction, 0.0), 1.0)
        out.append((tc, ok, fraction))
    return out


def _full_pass(ok: bool, fraction: float | None) -> bool:
    """A test fully passes only when accepted at full credit (J7: a
    partial award must not satisfy BINARY/SUBTASKS all-pass rules)."""
    return ok and (fraction is None or fraction >= 1.0)


def _credit(tc: TestCase, ok: bool, fraction: float | None) -> int | float:
    """Points credited by one test under PARTIAL_PER_TEST semantics."""
    if fraction is not None:
        return tc.points * fraction
    return tc.points if ok else 0


def aggregate_score(
    scoring_mode: str, test_results: Iterable[TestOutcome]
) -> tuple[int | float, int]:
    """Aggregate per-test outcomes into (score, full_score).

    ``test_results`` is an iterable of ``(TestCase, passed)`` pairs or
    ``(TestCase, passed, fraction)`` triples (checker protocol v2 / J7:
    ``fraction`` scales the test's points under PARTIAL_PER_TEST) in
    execution order. ``Submission.score`` is a FloatField, so a float
    award (fractional credit) is part of the honest return domain.
    """
    ordered = _normalized(test_results)
    full = full_score_for([tc for tc, _, _ in ordered])
    if scoring_mode == Problem.ScoringMode.BINARY:
        all_full = ordered and all(_full_pass(ok, f) for _, ok, f in ordered)
        return (full if all_full else 0), full
    if scoring_mode == Problem.ScoringMode.SUBTASKS:
        ungrouped, groups = group_tests([tc for tc, _, _ in ordered])
        outcome = {id(tc): (ok, f) for tc, ok, f in ordered}
        # Ungrouped tests score individually (partial credit allowed);
        # a subtask group is all-or-nothing at FULL credit per member.
        score: int | float = sum(_credit(tc, *outcome[id(tc)]) for tc in ungrouped)
        for members in groups.values():
            if all(_full_pass(*outcome[id(tc)]) for tc in members):
                score += members[0].points
        return score, full
    # PARTIAL_PER_TEST (default)
    return sum(_credit(tc, ok, f) for tc, ok, f in ordered), full
