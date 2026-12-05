
// ---- OpenTodo backlog snapshot -> dailytrace (every 15 minutes) ----
// The webhook workflow already snapshots after every task event. This run is
// the backstop for changes that send no webhook: a due date passing at
// midnight makes a task overdue, and missed deliveries.
// Input: the GET /api/v1/tasks response from the previous node.

const SLOT_MS = 15 * 60 * 1000;

// Stamp with the trigger time, which is before the fetch (see
// recordSnapshots). Fall back to now if the trigger gave no usable time.
const fired = Date.parse(($('Every 15 minutes').first().json || {}).timestamp);
const at = Number.isFinite(fired) ? fired : Date.now();
const slot = Math.floor(at / SLOT_MS) * SLOT_MS;

const counts = await recordSnapshots(this.helpers, $input.first().json, at,
  // One key per metric per 15-minute slot.
  (metricKey) => `opentodo:snapshot:${metricKey}:${slot}`);

return [{ json: { ok: true, at: iso(at), ...counts } }];
