"""Sync tool access from Google Groups.

    python sync.py                      # dry run: print and post the diff, change nothing
    python sync.py --apply              # apply adds, role changes and removals
    python sync.py --apply --force      # also apply removals above the safety limits
    python sync.py --only github        # one tool

Dry run is the default, so a misconfigured schedule can't remove anyone.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import urllib.request
from typing import Iterable

import yaml

from directory import Directory
from model import Change, Connector

log = logging.getLogger("access-sync")


# --------------------------------------------------------------------------- planning

def desired_roles(directory: Directory, roles: list[dict]) -> dict[str, str]:
    """email -> role. Rules are in priority order; the first group that matches wins."""
    out: dict[str, str] = {}
    for rule in roles:
        for email in directory.members(rule["group"]):
            out.setdefault(email, rule["role"])
    return out


def plan(conn: Connector, directory: Directory,
         current: dict[str, str] | None = None) -> tuple[list[Change], list[str]]:
    cfg = conn.cfg
    ignore = {i.lower() for i in cfg.get("ignore", [])}
    warnings: list[str] = []

    desired: dict[str, str] = {}
    for email, role in desired_roles(directory, cfg["roles"]).items():
        key = conn.key_for(email)
        if key is None:
            warnings.append(f"{conn.name}: {email} should have access but has no account mapping")
            continue
        desired[key.lower()] = role

    if current is None:
        current = conn.list_members()
    actual = {k.lower(): r for k, r in current.items()}
    changes: list[Change] = []

    for key, role in sorted(desired.items()):
        if key in ignore:
            continue
        if key not in actual:
            changes.append(Change(conn.name, "add", key, role, lambda k=key, r=role: conn.add(k, r)))
        elif actual[key] != role:
            changes.append(Change(conn.name, "set_role", key, f"{actual[key]} -> {role}",
                                  lambda k=key, r=role: conn.set_role(k, r)))

    for key in sorted(actual):
        if key not in desired and key not in ignore:
            changes.append(Change(conn.name, "remove", key, actual[key], lambda k=key: conn.remove(k)))

    changes.extend(conn.extra_changes(directory, ignore))
    return changes, warnings


def removal_guard(changes: Iterable[Change], current_count: int, limits: dict) -> str | None:
    """Return a reason to stop if this run removes too many people from one tool."""
    removals = sum(1 for c in changes if c.action in ("remove", "team_remove"))
    max_n = limits.get("max_removals", 2)
    max_pct = limits.get("max_removal_pct", 10)
    if removals > max_n:
        return f"{removals} removals exceeds max_removals={max_n}"
    if current_count and removals * 100 / current_count > max_pct:
        return f"{removals}/{current_count} removals exceeds max_removal_pct={max_pct}"
    return None


# --------------------------------------------------------------------------- running

def build_connector(name: str, cfg: dict) -> Connector:
    if name == "github":
        from connectors.github import GitHub
        return GitHub(cfg, token=os.environ["GITHUB_TOKEN"])
    if name == "linear":
        from connectors.linear import Linear
        return Linear(cfg, api_key=os.environ["LINEAR_API_KEY"])
    raise ValueError(f"no connector for {name!r}")


def notify(lines: list[str]) -> bool:
    """Post to #access-log. Logs also go to stdout for Cloud Logging -> locked GCS bucket.

    Returns False if the Slack post failed, so the run can exit non-zero."""
    for line in lines:
        log.info(line)
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if url and lines:
        body = json.dumps({"text": "\n".join(lines)}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10)
        except Exception as e:  # changes may already be applied; never lose the exit code
            log.error("could not post to Slack: %s", e)
            return False
    return True


def run_app(conn: Connector, directory: Directory, limits: dict, apply: bool, force: bool) -> tuple[list[str], bool]:
    """Plan and (maybe) apply one tool. Returns report lines and whether everything succeeded."""
    current = conn.list_members()
    changes, warnings = plan(conn, directory, current)
    lines = [f"WARN {w}" for w in warnings]
    if not changes:
        return lines + [f"{conn.name}: in sync ({len(current)} members)"], True

    mode = "APPLY" if apply else "DRY RUN"
    lines.append(f"{conn.name}: {len(changes)} change(s) [{mode}]")
    lines += [f"  {c}" for c in changes]

    reason = removal_guard(changes, len(current), limits)
    if reason and not force:
        lines.append(f"STOPPED {conn.name}: {reason}. Nothing applied. Re-run with --force after checking.")
        return lines, False
    if not apply:
        return lines, True

    ok = True
    for c in changes:
        try:
            c.apply()
        except Exception as e:  # keep going; report every failure
            ok = False
            lines.append(f"FAILED {c}: {e}")
    return lines, ok


def main(argv: list[str] | None = None, directory: Directory | None = None,
         connectors: dict[str, Connector] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="mapping.yaml")
    p.add_argument("--apply", action="store_true", help="make changes (default is dry run)")
    p.add_argument("--force", action="store_true", help="ignore the mass-removal limits")
    p.add_argument("--only", action="append", help="sync only this tool (repeatable)")
    p.add_argument("--credentials", help="service account JSON (default: ambient credentials)")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    with open(args.config) as f:
        config = yaml.safe_load(f)

    if directory is None:
        from directory import GoogleDirectory
        domain = config["google"].get("domain")
        if not domain:  # fail closed: without it, outside addresses would get access
            raise SystemExit("google.domain (a domain or list of domains) is required in the config")
        directory = GoogleDirectory(config["google"]["delegated_admin"], args.credentials, domain)

    limits = config.get("limits", {})
    all_ok = True
    report: list[str] = []
    for name, cfg in config["apps"].items():
        if args.only and name not in args.only:
            continue
        try:
            conn = (connectors or {}).get(name) or build_connector(name, cfg)
            conn.cfg = cfg
            lines, ok = run_app(conn, directory, limits, args.apply, args.force)
        except Exception as e:
            lines, ok = [f"ERROR {name}: {e}"], False
        report += lines
        all_ok &= ok

    posted = notify(report)
    return 0 if all_ok and posted else 1


if __name__ == "__main__":
    sys.exit(main())
