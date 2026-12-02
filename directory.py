"""Reads Google Group membership, expanding nested groups.

Only needs the read-only scope admin.directory.group.member.readonly.
"""
from __future__ import annotations

from typing import Protocol

SCOPES = ["https://www.googleapis.com/auth/admin.directory.group.member.readonly"]


class Directory(Protocol):
    def members(self, group: str) -> set[str]:
        """Active user emails in `group`, nested groups expanded."""


class GoogleDirectory:
    def __init__(self, delegated_admin: str, credentials_file: str | None = None):
        # Imported here so tests and dry runs of other parts don't need the libs.
        import google.auth
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        if credentials_file:
            creds = service_account.Credentials.from_service_account_file(
                credentials_file, scopes=SCOPES
            )
        else:
            # On Cloud Run: the attached service account via ADC.
            creds, _ = google.auth.default(scopes=SCOPES)
        if hasattr(creds, "with_subject"):
            creds = creds.with_subject(delegated_admin)
        self._api = build("admin", "directory_v1", credentials=creds, cache_discovery=False)
        self._cache: dict[str, set[str]] = {}

    def _list(self, group: str) -> list[dict]:
        out, token = [], None
        while True:
            resp = self._api.members().list(groupKey=group, pageToken=token, maxResults=200).execute()
            out.extend(resp.get("members", []))
            token = resp.get("nextPageToken")
            if not token:
                return out

    def members(self, group: str, _seen: frozenset[str] = frozenset()) -> set[str]:
        group = group.lower()
        if group in self._cache:
            return self._cache[group]
        if group in _seen:  # nesting cycle
            return set()
        emails: set[str] = set()
        for m in self._list(group):
            if m.get("type") == "GROUP":
                emails |= self.members(m["email"], _seen | {group})
            elif m.get("type") == "USER" and m.get("status", "ACTIVE") == "ACTIVE":
                emails.add(m["email"].lower())
            # CUSTOMER (whole-domain) members are ignored on purpose.
        self._cache[group] = emails
        return emails
