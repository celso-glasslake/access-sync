# access-sync

Keeps tool access in line with Google Groups. Google Groups decide who has access; this job applies that to each tool.

| File | What it does |
| --- | --- |
| `mapping.yaml` | Which group grants which role in each tool, GitHub usernames, ignored bot accounts, safety limits |
| `sync.py` | Plans and applies changes. Dry run unless `--apply` |
| `directory.py` | Reads Google Group members, expanding nested groups (read-only scope) |
| `connectors/github.py` | Org membership, roles, pending invites, team membership |
| `connectors/linear.py` | Workspace membership, admin role, invites, suspension |
| `expire.py` | Removes expired `access-*` grants listed in `grants.yaml` (separate credential) |

## Safety

- **Dry run by default.** Nothing changes without `--apply`.
- **Mass-removal stop.** If a run would remove more than `max_removals` users, or more than `max_removal_pct` of a tool's members, nothing is applied to that tool and the run reports `STOPPED`. Re-run with `--force` after checking.
- **Ignore list.** Bots and break-glass accounts under `ignore:` are never added, changed or removed.
- **One failure doesn't stop the rest.** Each failed change is reported, and the exit code is 1.
- **Least privilege.** The sync job reads Google with `admin.directory.group.member.readonly`. Only `expire.py` (the Slack approval app's identity) can write to groups, and it refuses anything that isn't an `access-*` group.

## Setup

1. **Google**
   - Create a service account in a dedicated GCP project and enable the Admin SDK API.
   - In Admin console → Security → API controls → Domain-wide delegation, grant its client ID the scope `https://www.googleapis.com/auth/admin.directory.group.member.readonly`.
   - Set `google.delegated_admin` to an admin account that can read groups.
2. **GitHub**
   - Create a GitHub App owned by the org with the permission Organization → Members: read & write. Install it on the org.
   - Mint an installation token at run time and pass it as `GITHUB_TOKEN`.
3. **Linear.** Create an API key from a dedicated admin bot user and pass it as `LINEAR_API_KEY`.
4. **Slack.** Create an incoming webhook for `#access-log` and pass it as `SLACK_WEBHOOK_URL`.
5. **Secrets.** Store all of the above in Secret Manager and mount them as env vars on a Cloud Run job.
6. **Schedule.** Run the job every 15 minutes with Cloud Scheduler:
   ```
   python sync.py --apply
   ```
   Start the first week without `--apply`.
7. **Audit log.** Route Cloud Run logs to a GCS bucket with a retention lock, so the audit trail can't be edited.

## Run locally

```
pip install -r requirements.txt
export GITHUB_TOKEN=... LINEAR_API_KEY=...
python sync.py --credentials sa.json            # dry run
python sync.py --credentials sa.json --only github
pytest -q
```

## Before the first `--apply`

- [ ] Fill `usernames:` in the GitHub section for everyone. Unmapped people show as `WARN` lines.
- [ ] Add every bot and service account to `ignore:`.
- [ ] Confirm the Linear mutation names in `connectors/linear.py` against Linear's API schema (see the note at the top of the file).
- [ ] Run a week of dry runs and read the diffs in `#access-log`.

## Adding a tool

Subclass `Connector` in `model.py` and implement `list_members`, `add`, `set_role` and `remove`. Register it in `build_connector` in `sync.py`, then add a section under `apps:` in `mapping.yaml`. PostHog and Better Stack are the next candidates. Both have member APIs.
