import datetime as dt
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import expire
import sync
from connectors.github import GitHub
from directory import GoogleDirectory
from model import Connector


class FakeDirectory:
    def __init__(self, groups):
        self.groups = groups

    def members(self, group):
        return set(self.groups.get(group, set()))


class FakeConnector(Connector):
    name = "fake"

    def __init__(self, cfg, members):
        super().__init__(cfg)
        self.members = dict(members)
        self.calls = []

    def list_members(self):
        return dict(self.members)

    def add(self, key, role):
        self.calls.append(("add", key, role))

    def set_role(self, key, role):
        self.calls.append(("set_role", key, role))

    def remove(self, key):
        self.calls.append(("remove", key))


CFG = {
    "roles": [
        {"group": "access-admins", "role": "admin"},
        {"group": "role-eng", "role": "member"},
    ],
    "ignore": ["bot@acme.com"],
}

DIR = FakeDirectory({
    "access-admins": {"ana@acme.com"},
    "role-eng": {"ana@acme.com", "ben@acme.com", "cy@acme.com"},
})


def test_first_matching_group_wins():
    assert sync.desired_roles(DIR, CFG["roles"]) == {
        "ana@acme.com": "admin", "ben@acme.com": "member", "cy@acme.com": "member"}


def test_plan_adds_changes_removes_and_respects_ignore():
    conn = FakeConnector(CFG, {"ana@acme.com": "member", "ben@acme.com": "member",
                               "old@acme.com": "member", "bot@acme.com": "admin"})
    changes, warnings = sync.plan(conn, DIR)
    got = {(c.action, c.key) for c in changes}
    assert got == {("set_role", "ana@acme.com"), ("add", "cy@acme.com"), ("remove", "old@acme.com")}
    assert warnings == []


def test_guard_limits():
    from model import Change
    three = [Change("x", "remove", str(i)) for i in range(3)]
    assert sync.removal_guard(three, 100, {"max_removals": 2})
    assert sync.removal_guard(three[:2], 10, {"max_removals": 2, "max_removal_pct": 10})  # 20%
    assert sync.removal_guard(three[:1], 100, {"max_removals": 2, "max_removal_pct": 10}) is None


def test_run_dry_run_changes_nothing_and_apply_does():
    conn = FakeConnector(CFG, {"ben@acme.com": "member"})
    lines, ok = sync.run_app(conn, DIR, {}, apply=False, force=False)
    assert ok and conn.calls == [] and any("DRY RUN" in l for l in lines)
    sync.run_app(conn, DIR, {}, apply=True, force=False)
    assert sorted(conn.calls) == [("add", "ana@acme.com", "admin"), ("add", "cy@acme.com", "member")]


def test_guard_blocks_whole_app_unless_forced():
    # Empty directory read = everyone would be removed.
    empty = FakeDirectory({})
    members = {f"u{i}@acme.com": "member" for i in range(5)}
    conn = FakeConnector(CFG, members)
    lines, ok = sync.run_app(conn, empty, {"max_removals": 2}, apply=True, force=False)
    assert not ok and conn.calls == [] and any("STOPPED" in l for l in lines)
    sync.run_app(conn, empty, {"max_removals": 2}, apply=True, force=True)
    assert len(conn.calls) == 5


def test_guard_counts_team_removals():
    from model import Change
    teams = [Change("x", "team_remove", str(i)) for i in range(3)]
    assert sync.removal_guard(teams, 100, {"max_removals": 2})


def test_guard_percentage_applies_to_team_removals():
    from model import Change
    one = [Change("x", "team_remove", "a")]
    assert sync.removal_guard(one, 5, {"max_removals": 2, "max_removal_pct": 10})  # 20%


def test_slack_failure_makes_run_exit_nonzero(tmp_path, monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "http://localhost:9/x")
    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump({"google": {}, "apps": {"fake": CFG}}))
    assert sync.main(["--config", str(path)], directory=DIR,
                     connectors={"fake": FakeConnector(CFG, {})}) == 1


def test_main_requires_google_domain(tmp_path):
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump({"google": {"delegated_admin": "a@acme.com"}, "apps": {}}))
    with pytest.raises(SystemExit):
        sync.main(["--config", str(path)])


def test_linear_guest_role_change_is_reported_not_silent():
    from types import SimpleNamespace
    from connectors.linear import Linear
    conn = Linear({}, "k", session=SimpleNamespace(headers={}))
    conn._roles, conn._user_ids = {"g@acme.com": "guest"}, {"g@acme.com": "id1"}
    with pytest.raises(RuntimeError, match="guest"):
        conn.set_role("g@acme.com", "member")


def test_github_pending_invitees_tracked_and_not_team_added():
    conn = gh({
        "/orgs/acme/members?role=member": [], "/orgs/acme/members?role=admin": [],
        "/orgs/acme/invitations": [{"login": "ben-gh", "role": "direct_member"}],
        "/orgs/acme/teams/engineering/members": [], "/orgs/acme/teams/leads/members": [],
    })
    conn.list_members()
    assert conn._pending == {"ben-gh"}
    assert not [c for c in conn.extra_changes(DIR, set()) if c.key == "ben-gh"]


def test_slack_failure_does_not_raise(monkeypatch):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "http://localhost:9/x")
    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    sync.notify(["hello"])


def test_failed_change_reported_and_others_continue():
    class Flaky(FakeConnector):
        def add(self, key, role):
            if key == "ana@acme.com":
                raise RuntimeError("boom")
            super().add(key, role)
    conn = Flaky(CFG, {"ben@acme.com": "member"})
    lines, ok = sync.run_app(conn, DIR, {}, apply=True, force=False)
    assert not ok and ("add", "cy@acme.com", "member") in conn.calls
    assert any(l.startswith("FAILED") and "boom" in l for l in lines)


def test_main_end_to_end(tmp_path, monkeypatch):
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    cfg = {"google": {"delegated_admin": "x@acme.com"}, "limits": {"max_removals": 2},
           "apps": {"fake": CFG}}
    path = tmp_path / "mapping.yaml"
    path.write_text(yaml.safe_dump(cfg))
    conn = FakeConnector(CFG, {})
    assert sync.main(["--config", str(path)], directory=DIR, connectors={"fake": conn}) == 0
    assert conn.calls == []
    assert sync.main(["--config", str(path), "--apply"], directory=DIR, connectors={"fake": conn}) == 0
    assert len(conn.calls) == 3


# ---------------------------------------------------------------- GitHub connector

class FakeResp:
    def __init__(self, data=None, status=200):
        self._data, self.status_code, self.links = data, status, {}

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self, routes):
        self.routes, self.headers, self.sent = routes, {}, []

    def get(self, url, params=None, timeout=None):
        key = url.replace("https://api.github.com", "")
        if params and "role" in params:
            key += f"?role={params['role']}"
        return FakeResp(self.routes.get(key, []))

    def request(self, method, url, json=None, timeout=None):
        self.sent.append((method, url.replace("https://api.github.com", ""), json))
        return FakeResp(status=204)


GH_CFG = {
    "org": "acme",
    "usernames": {"ana@acme.com": "Ana-GH", "ben@acme.com": "ben-gh"},  # cy has no mapping
    "roles": [{"group": "access-admins", "role": "admin"}, {"group": "role-eng", "role": "member"}],
    "teams": {"engineering": ["role-eng"], "leads": ["access-admins"]},
    "ignore": ["ci-bot"],
}


def gh(routes):
    return GitHub(GH_CFG, token="t", session=FakeSession(routes))


def test_github_plan_with_invites_unmapped_users_and_teams():
    conn = gh({
        "/orgs/acme/members?role=member": [{"login": "ana-gh"}, {"login": "gone-user"}, {"login": "ci-bot"}],
        "/orgs/acme/members?role=admin": [],
        "/orgs/acme/invitations": [{"login": "ben-gh", "role": "direct_member"}, {"login": None, "role": "admin"}],
        "/orgs/acme/teams/engineering/members": [{"login": "ana-gh"}],
        "/orgs/acme/teams/leads/members": [{"login": "ana-gh"}, {"login": "ben-gh"}],
    })
    changes, warnings = sync.plan(conn, DIR)
    got = {(c.action, c.key, c.detail) for c in changes}
    assert got == {
        ("set_role", "ana-gh", "member -> admin"),
        ("remove", "gone-user", "member"),
        ("team_remove", "ben-gh", "leads"),  # ben is a pending invitee: no team_add
    }
    assert warnings == ["github: cy@acme.com should have access but has no account mapping"]


def test_github_apply_hits_expected_endpoints():
    conn = gh({"/orgs/acme/members?role=member": [], "/orgs/acme/members?role=admin": [],
               "/orgs/acme/invitations": []})
    conn.add("ben-gh", "member")
    conn.remove("gone-user")
    assert conn.s.sent == [("PUT", "/orgs/acme/memberships/ben-gh", {"role": "member"}),
                           ("DELETE", "/orgs/acme/memberships/gone-user", None)]


# ---------------------------------------------------------------- Google directory

def test_nested_groups_expand_and_skip_suspended_and_cycles():
    data = {
        "access-aws-dev": [{"type": "GROUP", "email": "role-eng"}, {"type": "USER", "email": "Zed@acme.com"}],
        "role-eng": [{"type": "USER", "email": "ana@acme.com"},
                     {"type": "USER", "email": "sus@acme.com", "status": "SUSPENDED"},
                     {"type": "GROUP", "email": "access-aws-dev"}],  # cycle
    }
    d = GoogleDirectory.__new__(GoogleDirectory)
    d._cache = {}
    d._list = lambda g: data[g]
    assert d.members("access-aws-dev") == {"ana@acme.com", "zed@acme.com"}
    # The cycle must not leave a truncated entry behind for the other group.
    assert d.members("role-eng") == {"ana@acme.com", "zed@acme.com"}


def test_directory_drops_outside_domain():
    d = GoogleDirectory.__new__(GoogleDirectory)
    d._cache, d._domains = {}, ("@acme.com", "@acme.io")
    d._list = lambda g: [{"type": "USER", "email": "a@acme.com"}, {"type": "USER", "email": "b@acme.io"},
                         {"type": "USER", "email": "x@evil.com"}]
    assert d.members("g") == {"a@acme.com", "b@acme.io"}


def test_directory_requires_a_domain(monkeypatch):
    import directory
    monkeypatch.setattr(directory, "make_credentials", lambda *a, **k: object())
    with pytest.raises(ValueError):
        GoogleDirectory("admin@acme.com", None, None)


def test_make_credentials_rejects_non_service_account_adc(monkeypatch):
    import google.auth
    import directory

    class UserCreds:  # e.g. gcloud user credentials
        pass

    monkeypatch.setattr(google.auth, "default", lambda scopes=None: (UserCreds(), "p"))
    with pytest.raises(RuntimeError, match="not a service account"):
        directory.make_credentials(["s"], "admin@acme.com")


def test_make_credentials_uses_with_subject_for_key_based_adc(monkeypatch):
    import google.auth
    import directory

    class KeyCreds:
        def with_scopes(self, scopes):
            self.scopes = scopes
            return self

        def with_subject(self, subject):
            self.subject = subject
            return self

    c = KeyCreds()
    seen = {}
    monkeypatch.setattr(google.auth, "default", lambda scopes=None: (seen.setdefault("s", scopes) and c, "p"))
    assert directory.make_credentials(["s"], "admin@acme.com") is c
    assert c.subject == "admin@acme.com" and "cloud-platform" in seen["s"][0]


# ---------------------------------------------------------------- expiry

def test_renewed_grant_is_not_expired():
    grants = [{"group": "access-aws-prod@acme.com", "email": "A@acme.com", "expires": "2026-11-01"},
              {"group": "access-aws-prod@acme.com", "email": "a@acme.com", "expires": "2026-12-20"}]
    assert expire.expired(grants, dt.date(2026, 12, 2)) == []


def test_expiry_dedupes_and_matches_email_case_insensitively():
    grants = [{"group": "access-x@acme.com", "email": "A@acme.com", "expires": "2026-01-01"},
              {"group": "access-x@acme.com", "email": "a@acme.com", "expires": "2026-02-01"}]
    assert len(expire.expired(grants, dt.date(2026, 12, 2))) == 1


def test_expiry_selects_past_dates_and_refuses_role_groups():
    grants = [{"group": "access-aws-prod@acme.com", "email": "a", "expires": "2026-12-01"},
              {"group": "access-aws-prod@acme.com", "email": "b", "expires": "2026-12-09"}]
    assert [g["email"] for g in expire.expired(grants, dt.date(2026, 12, 2))] == ["a"]
    with pytest.raises(ValueError):
        expire.expired([{"group": "role-eng@acme.com", "email": "a", "expires": "2020-01-01"}], dt.date.today())
