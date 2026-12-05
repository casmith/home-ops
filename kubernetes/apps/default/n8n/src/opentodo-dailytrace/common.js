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

// What counts as a task for these metrics: OpenTodo's own Statistics leave
// out start-guide samples, habits are tracked separately, and a skipped
// occurrence is not a completion.
const countable = (t) => t && !t.sample && !t.habit && !t.skipped;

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

// ---- backlog snapshot (shared by the scheduled and the per-event workflows) ----
const TZ = 'America/Chicago';

// Counts open, overdue and inbox tasks in a GET /api/v1/tasks response and
// records each as a MetricRecorded reading. dailytrace keeps the reading with
// the latest recorded_at for each day.
//
// `at` (Unix ms) must be taken before the task list was fetched. It is sent
// as both occurredAt and recordedAt. A snapshot that started fetching later
// sees the same or newer state, so the latest stamp is always the truest
// reading, even when two snapshots' POSTs land out of order.
//
// `keyFor(metricKey)` names the idempotency key, so a retried run can't
// double-write.
async function recordSnapshots(helpers, response, at, keyFor) {
  const open = ((response && response.tasks) || []).filter(
    (t) => countable(t) && !t.completed_at && !t.deleted_at,
  );
  // The user's date as YYYY-MM-DD (en-CA formats that way). A due date is a
  // floating calendar day; a task is overdue once that day has passed.
  const today = new Intl.DateTimeFormat('en-CA', { timeZone: TZ }).format(new Date(at));
  const counts = {
    'tasks.open': open.length,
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
