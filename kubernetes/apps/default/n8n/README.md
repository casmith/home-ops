# n8n

Two directories hold workflows, under two different contracts. Read which one you
are in before editing.

| Directory | Contract |
| --- | --- |
| `app/workflows/` | **Git is the source of truth.** Flux applies these and an init container imports them into n8n on every rollout. Editing one of these workflows in the n8n UI is temporary — the next deploy overwrites it. |
| `workflows/` | **Snapshots only.** Nothing applies these. They are restorable backups and a way to review logic in a diff. They drift the moment someone touches the UI. |

New workflows should go in `app/workflows/`. The snapshot directory exists for
workflows that cannot be managed declaratively — see below.

## How `app/workflows/` reaches n8n

n8n has no filesystem source of truth for workflows; it reads them from Postgres
and nowhere else. So the declarative path is an importer, not a mount:

```
git commit
  └─ Flux applies kubernetes/apps/default/n8n/app
      └─ configMapGenerator -> ConfigMap n8n-workflows
          └─ reloader.stakater.com/auto rolls the Deployment
              └─ initContainer init-workflows:
                   n8n import:workflow --separate --input=/workflows
                     └─ upsert into Postgres, then n8n starts
```

Three things about this are load-bearing:

- **Every workflow JSON must carry a stable `id`.** The import upserts on it
  (`ImportService` does `tx.upsert(WorkflowEntity, ..., ['id'])`). A file with no
  `id` gets a freshly generated nanoid instead, so it lands as a **brand new
  workflow on every single deploy** rather than updating the existing one.
- **The ConfigMap name is not hashed** (`disableNameSuffixHash: true`). The
  HelmRelease references it by name inside `values:`, and Kustomize's
  nameReference transformer does not rewrite references buried in Helm values. A
  hashed name would leave the init container unable to mount. The rollout is
  driven by the reloader annotation instead.
- **`DB_TYPE: postgresdb` is repeated on the init container.** It is set on the
  app container, not in `n8n-secret`. Without it the CLI silently falls back to
  its sqlite default, imports into a throwaway file inside the init container,
  and exits 0 — a green deploy that changed nothing.

### Consequences worth knowing

- **UI edits to a managed workflow are lost** on the next rollout. Either stop
  editing it in the UI, or export it back to `app/workflows/` afterwards.
- **Import deactivates workflows, so the importer re-publishes them.**
  `--activeState=fromJson` does not help: n8n refuses it outside queue or
  multi-main mode. Instead, after importing, the init container runs
  `n8n publish:workflow --id=<id>` for every id in `N8N_PUBLISH_WORKFLOWS`
  (HelmRelease). Add a workflow's id there if it has a webhook or schedule
  trigger and must run unattended. Manual-trigger workflows stay unpublished.
- **Deleting a file does not delete the workflow.** The importer only upserts.
  Removing a workflow from n8n is a manual step (or an API call).
- **Credentials are not in git and should not be.** The JSON references them by
  id. Either the credential already exists in the instance (created in the UI),
  or it is imported declaratively. In that case an ExternalSecret renders it
  from 1Password in `n8n import:credentials` format with a fixed id. The
  importer loads it from `/credentials` and encrypts it with
  `N8N_ENCRYPTION_KEY`, upserting on the id. See `externalsecret-opentodo.yaml`.
- **Secrets that a Code node needs are rendered in, not committed.** Code nodes
  can't read credentials, and env access stays blocked
  (`N8N_BLOCK_ENV_ACCESS_IN_NODE`). So a workflow carries a placeholder such as
  `__OPENTODO_WEBHOOK_SECRET__`, and the importer replaces it from its own env
  before importing. A placeholder with no value fails the init container.
- A malformed workflow fails the init container, so the new pod never goes Ready.
  With `replicas: 1` and `RollingUpdate` the old pod keeps serving, so a bad
  commit blocks the deploy rather than taking n8n down.

### Code node sources

A Code node doesn't embed its JavaScript in the workflow JSON. Its `jsCode`
names the files to use instead, for example
`"jsCode": "__INCLUDE__ common.js events.js"`, and the importer
(`app/importer/render-workflows.js`) pastes those files in, concatenated, before
importing. The files are listed in the `configMapGenerator` next to the
workflows, so they ship in the same ConfigMap. ConfigMap keys are file names,
so names must be unique across workflows (Kustomize refuses duplicates). A
missing file fails the init container.

So: edit the `.js` files for logic, and the workflow JSON for nodes and wiring.
To add a source file, list it in `app/kustomization.yaml`.

## Why not n8n's built-in Source Control

n8n ships a real git integration (Settings → Source Control), and it is the right
answer — but it is **Enterprise-licensed**. This instance is community: there is no
license key in `n8n-secret` or the HelmRelease env, and `/rest/settings` reports
only `ldap`, `oidc` and `saml` under `enterprise`. The importer above is the
community-edition substitute.

## Why `add-expense-from-email.json` is still a snapshot

It has **redacted secrets inline**: its `X-API-TOKEN` header values read
`<REDACTED - see 1Password: invoiceninja>`. Moving that file into `app/workflows/`
would import those literal strings over a working workflow and break the Invoice
Ninja calls on the next deploy. Making it declarative means first moving the token
out of the node parameters and into an n8n credential. Until then it stays here.

## Re-exporting a snapshot

Needs an n8n API key (Settings -> n8n API). The public API is enabled and listens on
the pod's port 5678.

```bash
KEY=<n8n api key>
ID=Gx0uRQGiKKHGwCYdJjRRM   # Add expense from email

kubectl exec -n default deploy/n8n -c app -- \
  wget -qO- --header="X-N8N-API-KEY: $KEY" --header='Accept: application/json' \
  "http://localhost:5678/api/v1/workflows/$ID"
```

Then keep only `name`, `nodes`, `connections`, `settings` (the rest is per-instance
churn like `versionId` and `updatedAt`) and redact the token values. A managed
workflow in `app/workflows/` keeps its `id` as well, since the import needs it.

## Restoring

`PUT /api/v1/workflows/$ID` with the same four fields, token values filled back in.
BusyBox `wget` in the n8n image cannot send a request body — use `node` with `fetch`
inside the pod, or run the request from somewhere with `curl`. For anything in
`app/workflows/`, prefer just rolling the Deployment — the importer is the restore.

## Workflows

| File | Workflow id | Managed | What it does |
| --- | --- | --- | --- |
| `workflows/add-expense-from-email.json` | `Gx0uRQGiKKHGwCYdJjRRM` | snapshot | Reads forwarded vendor receipts over IMAP, parses the vendor, charged total and receipt date, then posts an expense to Invoice Ninja. Vendors are matched by name against the Invoice Ninja vendor list. Add a vendor by adding a matcher in `ShouldProcess` and an amount pattern in `ParseEmail`. |
| `app/workflows/opentodo-events-to-dailytrace.json` | `OpenTodoEvents01` | git, published | Webhook `POST /webhook/opentodo`. Verifies OpenTodo's HMAC signature and turns task events into dailytrace `MetricIncremented` events: `task.created` adds to `tasks.created`; `task.completed` adds to `tasks.completed`, and `task.reopened` takes one off; deleting an open task, or its project, adds to `tasks.deleted` and takes it back out of `tasks.created`, and a restore reverses that. After every verified event, edits included, it re-reads the task and project lists, records deletions (a task in a deleted project counts as deleted) and Trash restores, and records fresh `tasks.open`, `tasks.overdue` and `tasks.inbox` snapshots. The backlog numbers are therefore live, not up to 15 minutes old. See [OpenTodo -> dailytrace](#opentodo---dailytrace). It also asks sync-todoist-to-habitica to sync; see [OpenTodo -> Habitica](#opentodo---habitica). |
| `app/workflows/opentodo-backlog-to-dailytrace.json` | `OpenTodoBacklog1` | git, published | Every 15 minutes. Reads the task list with the read token and records `tasks.open`, `tasks.overdue` and `tasks.inbox` as dailytrace `MetricRecorded` snapshots. This is the backstop for changes that send no webhook, such as a due date passing at midnight, and for missed deliveries. The webhook workflow snapshots on every event. |
| `app/workflows/opentodo-backfill-to-dailytrace.json` | `OpenTodoBackfil1` | git | Manually triggered. Rebuilds `tasks.created`, `tasks.completed` and `tasks.deleted` history from every task's timestamps, Trash included (`include_deleted=true`), through dailytrace's `/api/events/batch`. Safe to re-run; run it again after an OpenTodo import, which fires no per-task webhooks. |
| `app/workflows/minecraft-world-reset.json` | `MinecraftReset01` | git | Manually triggered. SSHs to `pve5-ubuntu-highmem-1` and runs `~/minecraft-reset-worlds.sh --dry-run`, which lists the Minecraft world folders a reset would delete without touching them, then parses the output into one item per world. See the note below. |

## Note on the Minecraft reset workflow

The script is owned by **calypso-deploy**
(`ansible/files/minecraft-reset-worlds.sh`); this workflow only invokes it. The
SSH command is `./minecraft-reset-worlds.sh --dry-run`. **Without `--dry-run` that
same command permanently deletes every Minecraft world on the host** — the main
level (which since 26.x contains the nether and the end) and every Multiverse
world. There is no undo; `--backup` moves the worlds aside instead, and is the
safer thing to reach for first.

The SSH node needs an `sshPrivateKey` credential for `192.168.10.50` as user
`ubuntu`, and its `authentication` parameter must stay `privateKey` — the node
defaults to `password`. The `credentials.id` in the committed JSON is a
placeholder until that credential exists.

## OpenTodo -> dailytrace

The three `opentodo-*` workflows feed OpenTodo task metrics into dailytrace's
event API (`dailytrace-backend:8081/api`). Their Code node sources are in
`app/workflows/opentodo-dailytrace/`; edit those directly. See
[Code node sources](#code-node-sources).

- **Idempotency.** Every event carries an `Idempotency-Key` that is a UUIDv5 of
  the fact, for example `opentodo:completed:<task id>:<completed_at>`, and never
  the delivery id. So retries, redeliveries (which get a new delivery id) and
  backfill re-runs all de-duplicate against each other. A reopen sends -1 for
  the original completion time, and a restore sends -1 for the original
  deletion time, so those days net to zero.
- **Repeating tasks.** Completing one creates an already-completed record of that
  occurrence and moves the task to its next date. OpenTodo sends one event per
  task, and "created" takes precedence, so the record arrives as `task.created`
  with `completed_at` set and no `task.completed` follows. The events workflow
  counts it in both `tasks.created` and `tasks.completed`, as the backfill does.
- **Live backlog numbers.** After every verified webhook event, the events
  workflow re-reads the task list and records `tasks.open`, `tasks.overdue` and
  `tasks.inbox`, so the dashboard's backlog figures move as soon as a task does.
  Snapshot keys are per delivery, so a retry de-duplicates. The 15-minute
  schedule stays as the backstop for changes that send no webhook (a due date
  passing at midnight) and for missed deliveries. dailytrace keeps the snapshot
  with the latest `recorded_at`. Each snapshot sends `recordedAt` as the time
  *before* it fetched the list, so a fetch that started later always wins,
  even if its POST lands first.
- **Deletions.** A task counts as deleted from the earlier of its own
  `deleted_at` and its project's. OpenTodo's docs say deleting a project "hides
  it and its tasks everywhere", but it only stamps the project and sends no
  `task.deleted`. Deleting an *open* task counts once in `tasks.deleted`
  (pruned backlog) and takes it back out of `tasks.created` on the day it was
  made, so a task added and then deleted nets to zero. Deleting a completed
  task is tidying up: nothing changes, and the completion stays counted.
  Deletions are derived from current state on every event and every 15
  minutes, never from the event alone. That catches project deletions and
  missed deliveries, and a deletion can't be counted twice. Restoring a task,
  or a project (which brings its tasks back), reverses the same keys.
  Archived projects are not deleted: their tasks still count, as in
  OpenTodo's own Statistics.
- **What counts.** Start-guide samples, habits and skipped occurrences are left
  out, matching OpenTodo's own Statistics. So are tasks in the projects listed
  in `EXCLUDED_PROJECTS` (`common.js`, by project id; currently Shopping), so
  errand lists don't inflate the backlog. Excluding a project doesn't remove
  what was already counted for its tasks, and a task moved in or out keeps
  whatever was recorded before the move. Subtasks count. `tasks.open`
  leaves out recurring tasks: they roll on to their next date when completed,
  so they never leave the backlog. They still count in the other metrics,
  including `tasks.overdue` when missed. Inbox means no project and no parent.
  Overdue means the due date is before today in
  America/Chicago.
- **Failure handling.** A bad signature, a stale timestamp (over 5 minutes) or a
  dailytrace error throws, so n8n answers 500 and OpenTodo retries. Ignored
  events answer 200. OpenTodo disables a webhook after 20 consecutive failed
  deliveries, so keep ignored events returning 200.
- **The OpenTodo side.** OpenTodo owner, Settings -> Integrations -> Webhooks:
  1. Turn on **Allow private network targets**.
  2. Add a webhook to `http://n8n.default.svc.cluster.local:5678/webhook/opentodo`
     with the events `task.created`, `task.completed`, `task.reopened`,
     `task.deleted`, `task.updated`, `project.deleted` and `project.updated`.
     `task.updated` and `project.updated` carry Trash restores, and they mean
     every edit runs the workflow. Without the project events, a project
     deletion is still caught within 15 minutes, but a project restore is
     missed.
  3. Save the `whsec_...` secret, shown once, as `WEBHOOK_SECRET` in the
     1Password item `opentodo`, next to `READ_TOKEN`.

  To rotate, delete the webhook and create it again with a new secret. Reloader
  re-runs the importer when the secret changes.
- **Requires** dailytrace with signed increments and `/events/batch`
  (casmith/dailytrace#6). Without it, reopen events and the backfill get a 400.

## OpenTodo -> Habitica

The events workflow doubles as the trigger for sync-todoist-to-habitica's
OpenTodo sync, so OpenTodo needs only the one webhook. After verifying a
delivery, the **Trigger Habitica sync** node calls the daemon's
`POST /sync` (`sync-todoist-to-habitica:8080`) with the `Habitica sync trigger
token` credential (id `HabiticaSync0001`). `externalsecret-opentodo.yaml`
renders it from `SYNC_TRIGGER_TOKEN` in the 1Password item
`sync-todoist-to-habitica`.

- The node runs before the dailytrace branch, so a dailytrace failure doesn't
  stop the sync request. *Record snapshots* is still the last node, so it still
  answers the webhook.
- Its errors never fail the delivery (`onError: continueRegularOutput`). A
  daemon that is down or restarting must not count towards OpenTodo's 20
  failed deliveries, which would disable the webhook for dailytrace too. The
  daemon's own 5-minute interval sync catches up.
- The daemon coalesces triggers, so a burst of edits runs at most two syncs.
- Imports send `import.completed`, not task events. This webhook doesn't
  subscribe to it, so an import reaches Habitica on the next interval sync.
