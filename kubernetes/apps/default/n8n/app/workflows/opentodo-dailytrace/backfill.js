
// ---- OpenTodo history backfill -> dailytrace ----
// Run by hand. Rebuilds tasks.created, tasks.completed and tasks.deleted from
// every task's created_at, completed_at and deletion time, with the same
// idempotency keys the live webhook uses. Safe to re-run at any time, for
// example after an import, which fires no per-task webhooks. Uses
// /events/batch, which also refreshes dailytrace's rollups for old dates.
//
// Both lists are fetched with include_deleted=true. A task in the Trash, or
// in a deleted project, still contributes its creation. If it was open when
// deleted, it is also counted as pruned and taken back out of created (see
// deletionItems).
//
// Limits: only the current state is known. Completions that were later
// reopened, and deletions that were later restored, are not reconstructed.
// Tasks purged from the Trash are gone entirely.

const tasks = stateTasks().filter(countable);
const items = [];
for (const t of tasks) {
  if (t.created_at) {
    items.push(increment('tasks.created', t.created_at, 1, `opentodo:created:${t.id}`));
  }
  if (t.completed_at) {
    items.push(increment('tasks.completed', t.completed_at, 1, `opentodo:completed:${t.id}:${t.completed_at}`));
  }
}
items.push(...deletionsFromState(tasks, stateProjects()));

const res = await postBatch(this.helpers, items);
return [{ json: { ok: true, tasks: tasks.length, events: items.length, ...res } }];
