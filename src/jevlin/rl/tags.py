"""RolloutTag: the `rollout` object a search or read carries."""
from dataclasses import dataclass

from ..run_keys import RunKeyInfo
from ..types import TAG_RE


@dataclass(frozen=True, slots=True)
class RolloutTag:
    """`question_id` and `rollout_id` are required, `group_id` optional; each is 1-128 of [A-Za-z0-9._:-], else
    a ValueError (a caller's error, not a cutoff violation). `to_wire()` is what `Client.search(rollout=...)`
    and `Client.fetch(rollout=...)` take."""

    question_id: str
    rollout_id: str
    group_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("question_id", "rollout_id", "group_id"):
            value = getattr(self, name)
            if value is None and name == "group_id":
                continue
            if not isinstance(value, str) or not TAG_RE.fullmatch(value):
                raise ValueError(f"{name} must be 1-128 of [A-Za-z0-9._:-]")

    def to_wire(self) -> dict[str, str]:
        """The service's object, with `group_id` only when set."""
        wire = {"question_id": self.question_id, "rollout_id": self.rollout_id}
        if self.group_id is not None:
            wire["group_id"] = self.group_id
        return wire

    @classmethod
    def for_run_key(cls, info: RunKeyInfo, question_id: str, rollout_id: str) -> "RolloutTag":
        """A tag for a call made with the run key `info` describes: it carries the key's `group_id` when the key
        has one (the service gives an untagged group the key's, and refuses another: `400 run_tag_pinned`)."""
        return cls(question_id, rollout_id, info.group_id)
