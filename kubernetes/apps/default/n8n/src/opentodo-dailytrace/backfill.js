
// ---- OpenTodo history backfill -> dailytrace ----
// Run by hand. Rebuilds tasks.created / tasks.completed from every task's
// created_at / completed_at, with the same idempotency keys the live webhook
// uses, so it is safe to re-run at any time (for example after an import,
// which fires no per-task webhooks). Uses /events/batch, which also refreshes
// dailytrace's rollups for old dates -- single /events writes older than 32
// days would not show up.
//
// Limits: only the current state is known, so completions that were later
// reopened are not reconstructed, and deleted tasks are not listed by the API.

const BATCH = 500;
const all = ($input.first().json.tasks || []).filter(countable);

const items = [];
for (const t of all) {
  if (t.created_at) {
    items.push(increment('tasks.created', t.created_at, 1, `opentodo:created:${t.id}`));
  }
  if (t.completed_at) {
    items.push(increment('tasks.completed', t.completed_at, 1, `opentodo:completed:${t.id}:${t.completed_at}`));
  }
}

let inserted = 0;
let duplicates = 0;
let rollupsRefreshed = true;
for (let i = 0; i < items.length; i += BATCH) {
  const events = items.slice(i, i + BATCH).map(({ idempotencyKey, event }) => ({ ...event, idempotencyKey }));
  const res = await this.helpers.httpRequest({
    method: 'POST',
    url: `${DAILYTRACE}/events/batch`,
    body: { events },
    json: true,
  });
  inserted += res.inserted || 0;
  duplicates += res.duplicates || 0;
  rollupsRefreshed = rollupsRefreshed && res.rollupsRefreshed !== false;
}

return [{ json: { ok: true, tasks: all.length, events: items.length, inserted, duplicates, rollupsRefreshed } }];
