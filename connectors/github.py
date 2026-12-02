"""GitHub org membership and team membership.

Auth: a GitHub App installation token (preferred) or fine-grained token with
organization "Members: read and write". Never a personal owner token.
"""
from __future__ import annotations

import requests

from model import Change, Connector

API = "https://api.github.com"
_INVITE_ROLES = {"direct_member": "member", "admin": "admin"}


class GitHub(Connector):
    name = "github"

    def __init__(self, cfg: dict, token: str, session: requests.Session | None = None):
        super().__init__(cfg)
        self.s = session or requests.Session()
        self._pending: set[str] = set()
        self.s.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    @property
    def org(self) -> str:
        return self.cfg["org"]

    # -- http
    def _get_all(self, path: str, **params) -> list[dict]:
        url, out = f"{API}{path}", []
        params = {"per_page": 100, **params}
        while url:
            r = self.s.get(url, params=params, timeout=30)
            r.raise_for_status()
            out.extend(r.json())
            url, params = r.links.get("next", {}).get("url"), None
        return out

    def _send(self, method: str, path: str, json: dict | None = None) -> None:
        r = self.s.request(method, f"{API}{path}", json=json, timeout=30)
        if method == "DELETE" and r.status_code == 404:
            return  # already gone
        r.raise_for_status()

    # -- identity
    def key_for(self, email: str) -> str | None:
        usernames = {k.lower(): v for k, v in self.cfg.get("usernames", {}).items()}
        login = usernames.get(email.lower())
        return login.lower() if login else None

    def _desired_usernames(self, directory, groups: list[str]) -> set[str]:
        out = set()
        for g in groups:
            for email in directory.members(g):
                login = self.key_for(email)
                if login:
                    out.add(login)
        return out

    # -- org membership
    def list_members(self) -> dict[str, str]:
        members = {m["login"].lower(): "member" for m in self._get_all(f"/orgs/{self.org}/members", role="member")}
        members |= {m["login"].lower(): "admin" for m in self._get_all(f"/orgs/{self.org}/members", role="admin")}
        self._pending = set()
        for inv in self._get_all(f"/orgs/{self.org}/invitations"):
            if inv.get("login"):  # email-only invites can't be matched to a username
                if inv["login"].lower() not in members:
                    self._pending.add(inv["login"].lower())
                members.setdefault(inv["login"].lower(), _INVITE_ROLES.get(inv.get("role"), "member"))
        return members

    def add(self, key: str, role: str) -> None:
        # Invites the user if they aren't a member yet.
        self._send("PUT", f"/orgs/{self.org}/memberships/{key}", {"role": role})

    def set_role(self, key: str, role: str) -> None:
        self._send("PUT", f"/orgs/{self.org}/memberships/{key}", {"role": role})

    def remove(self, key: str) -> None:
        # Removes a member, or cancels a pending invitation.
        self._send("DELETE", f"/orgs/{self.org}/memberships/{key}")

    # -- teams
    def extra_changes(self, directory, ignore: set[str]) -> list[Change]:
        staying = self._desired_usernames(directory, [r["group"] for r in self.cfg["roles"]])
        changes: list[Change] = []
        for slug, groups in self.cfg.get("teams", {}).items():
            want = self._desired_usernames(directory, groups) - ignore
            have = {m["login"].lower() for m in self._get_all(f"/orgs/{self.org}/teams/{slug}/members")}
            # Pending invitees can't be team members yet; adding them would repeat every run.
            for login in sorted(want - have - self._pending):
                changes.append(Change(self.name, "team_add", login, slug,
                                      lambda l=login, t=slug: self._send(
                                          "PUT", f"/orgs/{self.org}/teams/{t}/memberships/{l}", {"role": "member"})))
            # People leaving the org drop out of teams anyway; only plan removals for those staying.
            for login in sorted((have - want - ignore) & staying):
                changes.append(Change(self.name, "team_remove", login, slug,
                                      lambda l=login, t=slug: self._send(
                                          "DELETE", f"/orgs/{self.org}/teams/{t}/memberships/{l}")))
        return changes
