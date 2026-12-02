"""Linear workspace membership via the GraphQL API.

Auth: an API key from a dedicated admin bot user. Removal suspends the user
(reversible) rather than deleting anything.

VERIFY before first --apply: the mutation names below (userSuspend,
userPromoteAdmin, userDemoteAdmin, organizationInviteCreate/Delete) match
Linear's current schema. Check them in the API explorer at
https://studio.apollographql.com/public/Linear-API. Dry runs only use the queries.
"""
from __future__ import annotations

import requests

from model import Connector

API = "https://api.linear.app/graphql"

USERS = """query($after: String) {
  users(first: 100, after: $after) {
    nodes { id email active admin guest }
    pageInfo { hasNextPage endCursor }
  }
}"""

INVITES = """query($after: String) {
  organizationInvites(first: 100, after: $after) {
    nodes { id email role acceptedAt }
    pageInfo { hasNextPage endCursor }
  }
}"""


class Linear(Connector):
    name = "linear"

    def __init__(self, cfg: dict, api_key: str, session: requests.Session | None = None):
        super().__init__(cfg)
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": api_key, "Content-Type": "application/json"})
        self._user_ids: dict[str, str] = {}
        self._invite_ids: dict[str, str] = {}
        self._roles: dict[str, str] = {}

    def _q(self, query: str, variables: dict | None = None) -> dict:
        r = self.s.post(API, json={"query": query, "variables": variables or {}}, timeout=30)
        r.raise_for_status()
        body = r.json()
        if body.get("errors"):
            raise RuntimeError(body["errors"])
        return body["data"]

    def _paged(self, query: str, field: str) -> list[dict]:
        out, after = [], None
        while True:
            page = self._q(query, {"after": after})[field]
            out.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                return out
            after = page["pageInfo"]["endCursor"]

    def list_members(self) -> dict[str, str]:
        members: dict[str, str] = {}
        self._roles = members
        self._user_ids.clear()
        self._invite_ids.clear()
        for u in self._paged(USERS, "users"):
            if not u["active"]:
                continue
            email = u["email"].lower()
            self._user_ids[email] = u["id"]
            members[email] = "admin" if u["admin"] else "guest" if u["guest"] else "member"
        for inv in self._paged(INVITES, "organizationInvites"):
            email = inv["email"].lower()
            if inv.get("acceptedAt") or email in members:
                continue
            self._invite_ids[email] = inv["id"]
            members[email] = str(inv.get("role") or "member").lower()
        return members

    def add(self, key: str, role: str) -> None:
        self._q("""mutation($input: OrganizationInviteCreateInput!) {
                     organizationInviteCreate(input: $input) { success } }""",
                {"input": {"email": key, "role": role}})

    def set_role(self, key: str, role: str) -> None:
        uid = self._user_ids.get(key)
        if uid is None:  # pending invite: re-invite with the new role
            self.remove(key)
            self.add(key, role)
            return
        if self._roles.get(key) == "guest":
            raise RuntimeError(f"{key} is a Linear guest; change guest -> {role} by hand "
                               "(admin promote/demote does not apply to guests)")
        mutation = "userPromoteAdmin" if role == "admin" else "userDemoteAdmin"
        self._q(f"mutation($id: String!) {{ {mutation}(id: $id) {{ success }} }}", {"id": uid})

    def remove(self, key: str) -> None:
        if key in self._user_ids:
            self._q("mutation($id: String!) { userSuspend(id: $id) { success } }", {"id": self._user_ids[key]})
        elif key in self._invite_ids:
            self._q("mutation($id: String!) { organizationInviteDelete(id: $id) { success } }",
                    {"id": self._invite_ids[key]})
