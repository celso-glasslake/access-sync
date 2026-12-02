"""Shared types for the sync engine and connectors."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from directory import Directory


@dataclass
class Change:
    app: str
    action: str          # add | set_role | remove | team_add | team_remove
    key: str             # email or username in that tool
    detail: str = ""
    apply: Callable[[], None] = field(default=lambda: None, repr=False)

    def __str__(self) -> str:
        return f"{self.app}: {self.action} {self.key}" + (f" ({self.detail})" if self.detail else "")


class Connector:
    """One tool. Subclasses talk to its API."""

    name = "base"

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def key_for(self, email: str) -> str | None:
        """The identity this tool uses for a person. None = unknown (warned, skipped)."""
        return email

    def list_members(self) -> dict[str, str]:
        """Current members and pending invites: key -> role."""
        raise NotImplementedError

    def add(self, key: str, role: str) -> None:
        raise NotImplementedError

    def set_role(self, key: str, role: str) -> None:
        raise NotImplementedError

    def remove(self, key: str) -> None:
        raise NotImplementedError

    def extra_changes(self, directory: Directory, ignore: set[str]) -> list[Change]:
        """Tool-specific changes beyond membership, e.g. GitHub teams."""
        return []
