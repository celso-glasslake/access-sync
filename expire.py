"""Remove expired access-* grants from Google Groups.

    python expire.py --grants grants.yaml            # dry run
    python expire.py --grants grants.yaml --apply

Runs as the Slack approval app's identity: the only credential allowed to write
to access-* groups (custom admin role scoped to those groups, scope
admin.directory.group.member). The main sync job stays read-only.

On Workspace Enterprise editions, use Google's native membership expiry instead
and delete this job.
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys

import yaml

SCOPES = ["https://www.googleapis.com/auth/admin.directory.group.member"]


def expired(grants: list[dict], today: dt.date) -> list[dict]:
    out = []
    for g in grants:
        if not g["group"].split("@")[0].startswith("access-"):
            raise ValueError(f"refusing to expire non access-* group: {g['group']}")
        if dt.date.fromisoformat(str(g["expires"])) < today:
            out.append(g)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--grants", default="grants.yaml")
    p.add_argument("--delegated-admin", required=True)
    p.add_argument("--credentials")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)

    with open(args.grants) as f:
        grants = yaml.safe_load(f) or []
    todo = expired(grants, dt.date.today())
    for g in todo:
        print(f"{'REMOVE' if args.apply else 'WOULD REMOVE'} {g['email']} from {g['group']} (expired {g['expires']})")
    if not args.apply or not todo:
        return 0

    import google.auth
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    if args.credentials:
        creds = service_account.Credentials.from_service_account_file(args.credentials, scopes=SCOPES)
    else:
        creds, _ = google.auth.default(scopes=SCOPES)
    creds = creds.with_subject(args.delegated_admin)
    api = build("admin", "directory_v1", credentials=creds, cache_discovery=False)

    failed = 0
    for g in todo:
        try:
            api.members().delete(groupKey=g["group"], memberKey=g["email"]).execute()
        except HttpError as e:
            if e.resp.status != 404:  # 404 = already removed
                failed += 1
                print(f"FAILED {g['email']} {g['group']}: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
