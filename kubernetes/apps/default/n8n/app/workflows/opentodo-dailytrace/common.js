// ---- shared helpers (kept identical across the OpenTodo -> dailytrace workflows) ----
const crypto = require('crypto');

const DAILYTRACE = 'http://dailytrace-backend.default.svc.cluster.local:8081/api';
const ACTOR = 'opentodo';
const UNIT = 'task';

// UUIDv5 under a fixed namespace, so the same OpenTodo fact always maps to the
// same dailytrace idempotency key. Live webhooks, redeliveries and backfill
// re-runs therefore de-duplicate against each other.
const NAMESPACE = 'ce3dad38-2368-4149-b431-b1b9f9c2b6ff';
function uuidv5(name) {
  const ns = Buffer.from(NAMESPACE.replace(/-/g, ''), 'hex');
  const h = crypto.createHash('sha1').update(ns).update(name, 'utf8').digest();
  h[6] = (h[6] & 0x0f) | 0x50;
  h[8] = (h[8] & 0x3f) | 0x80;
  const x = h.subarray(0, 16).toString('hex');
  return `${x.slice(0, 8)}-${x.slice(8, 12)}-${x.slice(12, 16)}-${x.slice(16, 20)}-${x.slice(20, 32)}`;
}

// dailytrace only accepts UTC "Z" timestamps; OpenTodo times are Unix ms.
const iso = (ms) => new Date(ms).toISOString();

// Projects whose tasks never count, matched on project id (a rename keeps the
// exclusion). Errands lists aren't backlog. Matching is on the task's own
// project_id: a task moved in or out keeps whatever was already counted for it.
const EXCLUDED_PROJECTS = new Set([
  'a67e828e-730a-4da8-8d6e-856cb313c425', // Shopping
]);

// What counts as a task for these metrics: OpenTodo's own Statistics leave
// out start-guide samples, habits are tracked separately, a skipped
// occurrence is not a completion, and excluded projects are left out.
const countable = (t) => t && !t.sample && !t.habit && !t.skipped
  && !(t.project_id && EXCLUDED_PROJECTS.has(t.project_id));

function increment(metricKey, occurredMs, value, key) {
  return {
    idempotencyKey: uuidv5(key),
    event: {
      metricKey,
      type: 'MetricIncremented',
      actor: ACTOR,
      occurredAt: iso(occurredMs),
      payload: { value, unit: UNIT },
    },
  };
}

// ---- deletions ----
// OpenTodo deletes a task by stamping its deleted_at. Deleting a project only
// stamps the project, but "hides it and its tasks everywhere" (OpenTodo docs,
// Trash), and sends no task.deleted. So a task counts as deleted from the
// earlier of its own deleted_at and its project's.
function deletedProjects(projectsResponse) {
  const m = new Map();
  for (const p of (projectsResponse && projectsResponse.projects) || []) {
    if (p.deleted_at) m.set(p.id, p.deleted_at);
  }
  return m;
}

function effectiveDeletedAt(task, delProjects) {
  const own = task.deleted_at || null;
  const viaProject = (task.project_id && delProjects.get(task.project_id)) || null;
  if (own && viaProject) return Math.min(own, viaProject);
  return own || viaProject;
}

// Deleting an open task counts as pruned backlog (tasks.deleted +1 on the
// deletion day), and takes it back out of tasks.created on the day it was
// made: a task added and then deleted was never really taken on. Deleting a
// completed task is tidying up and changes nothing.
function deletionItems(task, deletedAt) {
  return [
    increment('tasks.deleted', deletedAt, 1, `opentodo:deleted:${task.id}:${deletedAt}`),
    increment('tasks.created', task.created_at, -1, `opentodo:uncreated:${task.id}:${deletedAt}`),
  ];
}

// The exact reverse, for a restore from the Trash. `from` is the deletion
// time being undone, so the keys pair up with deletionItems.
function restoreItems(task, from) {
  return [
    increment('tasks.deleted', from, -1, `opentodo:restored:${task.id}:${from}`),
    increment('tasks.created', task.created_at, 1, `opentodo:recreated:${task.id}:${from}`),
  ];
}

// Deletions derived from current state rather than from task.deleted events.
// That catches project deletions, which send no task events, and missed
// deliveries. Every key is idempotent, so running this on every event and
// every 15 minutes re-sends only duplicates. The list holds whatever is still
// in the Trash, at most 30 days of it.
function deletionsFromState(tasks, delProjects) {
  const items = [];
  for (const t of tasks) {
    if (!countable(t) || t.completed_at || !t.created_at) continue;
    const at = effectiveDeletedAt(t, delProjects);
    if (at) items.push(...deletionItems(t, at));
  }
  return items;
}

// POSTs increments through /events/batch: one request, idempotent per item,
// already-recorded items are reported as duplicates.
async function postBatch(helpers, items, size = 500) {
  let inserted = 0;
  let duplicates = 0;
  let rollupsRefreshed = true;
  for (let i = 0; i < items.length; i += size) {
    const events = items.slice(i, i + size).map(({ idempotencyKey, event }) => ({ ...event, idempotencyKey }));
    const res = await helpers.httpRequest({
      method: 'POST',
      url: `${DAILYTRACE}/events/batch`,
      body: { events },
      json: true,
    });
    inserted += res.inserted || 0;
    duplicates += res.duplicates || 0;
    // Only batches that inserted something trigger (and report) a refresh.
    if (res.inserted) rollupsRefreshed = rollupsRefreshed && res.rollupsRefreshed !== false;
  }
  return { inserted, duplicates, rollupsRefreshed };
}

// ---- backlog snapshot (shared by the scheduled and the per-event workflows) ----
// Input nodes: "Get OpenTodo tasks" and "Get OpenTodo projects", both with
// include_deleted=true.
const stateTasks = () => ($('Get OpenTodo tasks').first().json.tasks || []);
const stateProjects = () => deletedProjects($('Get OpenTodo projects').first().json);
const TZ = 'America/Chicago';

// Counts open, overdue and inbox tasks and records each as a MetricRecorded
// reading. `tasks` may include deleted ones; deletion is judged with
// effectiveDeletedAt, so tasks in a deleted project are not open. dailytrace keeps the reading with
// the latest recorded_at for each day.
//
// `at` (Unix ms) must be taken before the task list was fetched. It is sent
// as both occurredAt and recordedAt. A snapshot that started fetching later
// sees the same or newer state, so the latest stamp is always the truest
// reading, even when two snapshots' POSTs land out of order.
//
// `keyFor(metricKey)` names the idempotency key, so a retried run can't
// double-write.
async function recordSnapshots(helpers, tasks, delProjects, at, keyFor) {
  const open = tasks.filter(
    (t) => countable(t) && !t.completed_at && !effectiveDeletedAt(t, delProjects),
  );
  // The user's date as YYYY-MM-DD (en-CA formats that way). A due date is a
  // floating calendar day; a task is overdue once that day has passed.
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: TZ }).format(new Date(at));
  const counts = {
    // A recurring task rolls on to its next date when completed, so it never
    // leaves the backlog. It still counts as overdue when missed.
    'tasks.open': open.filter((t) => !t.recurrence).length,
    'tasks.overdue': open.filter((t) => t.due && t.due.date && t.due.date < today).length,
    'tasks.inbox': open.filter((t) => !t.project_id && !t.parent_id).length,
  };
  for (const [metricKey, value] of Object.entries(counts)) {
    await helpers.httpRequest({
      method: 'POST',
      url: `${DAILYTRACE}/events`,
      headers: { 'Idempotency-Key': uuidv5(keyFor(metricKey)) },
      body: {
        metricKey,
        type: 'MetricRecorded',
        actor: ACTOR,
        occurredAt: iso(at),
        recordedAt: iso(at),
        payload: { value, unit: UNIT },
      },
      json: true,
    });
  }
  return counts;
}
