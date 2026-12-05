
// ---- OpenTodo backlog snapshot -> dailytrace (every 15 minutes) ----
// The webhook workflow already does this after every event. This run is the
// backstop for changes that send no webhook (a due date passing at midnight)
// and for missed deliveries:
//  1. Records any deletion not yet counted, project deletions included (see
//     deletionsFromState). Idempotent.
//  2. Records the open, overdue and inbox snapshots.

const SLOT_MS = 15 * 60 * 1000;

// Stamp with the trigger time, which is before the fetch (see
// recordSnapshots). Fall back to now if the trigger gave no usable time.
const fired = Date.parse(($('Every 15 minutes').first().json || {}).timestamp);
const at = Number.isFinite(fired) ? fired : Date.now();
const slot = Math.floor(at / SLOT_MS) * SLOT_MS;

const tasks = stateTasks();
const delProjects = stateProjects();
const deletions = await postBatch(this.helpers, deletionsFromState(tasks, delProjects));
const counts = await recordSnapshots(this.helpers, tasks, delProjects, at,
  // One key per metric per 15-minute slot.
  (metricKey) => `opentodo:snapshot:${metricKey}:${slot}`);

return [{ json: { ok: true, at: iso(at), deletions, ...counts } }];
