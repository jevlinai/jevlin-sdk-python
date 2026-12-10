"""Checked by `mypy --strict` in CI and never run (the name does not match test*.py).

With `warn_unused_ignores`, the ignore below is an error if `date_evidence` ever widens to Any.
"""
from jevlin import DateEvidence, SearchResult


def use(res: SearchResult) -> None:
    evidence: DateEvidence | None = res.merged[0].date_evidence
    x: int = res.merged[0].date_evidence  # type: ignore[assignment]
    print(evidence, x)
