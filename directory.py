"""Reads Google Group membership, expanding nested groups.

Only needs the read-only scope admin.directory.group.member.readonly.
"""
from __future__ import annotations

from typing import Protocol

SCOPES = ["https://www.googleapis.com/auth/admin.directory.group.member.readonly"]


class Directory(Protocol):
    def members(self, group: str) -> set[str]:
        """Active user emails in `group`, nested groups expanded."""


def make_credentials(scopes: list[str], subject: str, credentials_file: str | None = None):
    """Credentials that impersonate `subject` via domain-wide delegation.

    With a key file, or ADC that is a service account key, this is a plain
    `with_subject`. On Cloud Run / GCE the ADC are metadata-server credentials, which
    cannot set a subject, so we sign the JWT through the IAM signBlob API instead. That needs
    the service account to have roles/iam.serviceAccountTokenCreator on itself.
    """
    import google.auth
    from google.auth import iam
    from google.auth.transport import requests as ga_requests
    from google.oauth2 import service_account

    if credentials_file:
        creds = service_account.Credentials.from_service_account_file(credentials_file, scopes=scopes)
        return creds.with_subject(subject)
    # cloud-platform is needed to call the IAM signBlob API on the metadata-server path.
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    if hasattr(creds, "with_subject"):
        return creds.with_scopes(scopes).with_subject(subject)
    if not hasattr(creds, "service_account_email"):
        raise RuntimeError("Application default credentials are not a service account; "
                           "run as a service account or pass --credentials")
    request = ga_requests.Request()
    creds.refresh(request)  # populates service_account_email
    signer = iam.Signer(request, creds, creds.service_account_email)
    return service_account.Credentials(
        signer, creds.service_account_email, "https://oauth2.googleapis.com/token",
        scopes=scopes, subject=subject)


class GoogleDirectory:
    _domains: tuple[str, ...] = ()

    def __init__(self, delegated_admin: str, credentials_file: str | None = None,
                 domain: str | list[str] | None = None):
        # Imported here so tests and dry runs of other parts don't need the libs.
        domains = [domain] if isinstance(domain, str) else list(domain or [])
        if not domains:  # validate before any network or credential work
            raise ValueError("at least one domain is required to filter group members")
        self._domains = tuple("@" + x.lower() for x in domains)
        from googleapiclient.discovery import build

        creds = make_credentials(SCOPES, delegated_admin, credentials_file)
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

    def members(self, group: str) -> set[str]:
        group = group.lower()
        if group not in self._cache:
            self._cache[group] = self._expand(group)
        return self._cache[group]

    def _expand(self, root: str) -> set[str]:
        """Walk the group graph once from `root`. Cycles are handled by a visited set, and
        only the complete result is cached (partial results from a cycle never are)."""
        emails: set[str] = set()
        seen: set[str] = set()
        stack = [root]
        while stack:
            group = stack.pop()
            if group in seen:
                continue
            seen.add(group)
            for m in self._list(group):
                if m.get("type") == "GROUP":
                    stack.append(m["email"].lower())
                elif m.get("type") == "USER" and m.get("status", "ACTIVE") == "ACTIVE":
                    email = m["email"].lower()
                    # Outside addresses never get access, even if someone adds them to a group.
                    if not self._domains or email.endswith(self._domains):
                        emails.add(email)
                # CUSTOMER (whole-domain) members are ignored on purpose.
        return emails
