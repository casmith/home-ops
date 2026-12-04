
// ---- OpenTodo backlog snapshot -> dailytrace ----
// Input: the GET /api/v1/tasks response from the previous node.
// dailytrace keeps the last MetricRecorded value of each day, so running this
// every 15 minutes gives a live "today" and a true end-of-day figure.

const TZ = 'America/Chicago';
const SLOT_MS = 15 * 60 * 1000;

const tasks = ($input.first().json.tasks || []).filter(
  (t) => countable(t) && !t.completed_at && !t.deleted_at,
);

// Today's date where the user lives, as YYYY-MM-DD (en-CA formats that way).
const today = new Intl.DateTimeFormat('en-CA', { timeZone: TZ }).format(new Date());
// A due date is a floating calendar day; it is overdue once that day has passed.
const overdue = tasks.filter((t) => t.due && t.due.date && t.due.date < today);
const inbox = tasks.filter((t) => !t.project_id && !t.parent_id);

const now = Date.now();
const slot = Math.floor(now / SLOT_MS) * SLOT_MS;
const snapshots = { 'tasks.open': tasks.length, 'tasks.overdue': overdue.length, 'tasks.inbox': inbox.length };

const results = {};
for (const [metricKey, value] of Object.entries(snapshots)) {
  await this.helpers.httpRequest({
    method: 'POST',
    url: `${DAILYTRACE}/events`,
    // One key per metric per 15-minute slot: a retried run can't double-write.
    headers: { 'Idempotency-Key': uuidv5(`opentodo:snapshot:${metricKey}:${slot}`) },
    body: {
      metricKey,
      type: 'MetricRecorded',
      actor: ACTOR,
      occurredAt: iso(now),
      payload: { value, unit: UNIT },
    },
    json: true,
  });
  results[metricKey] = value;
}

return [{ json: { ok: true, at: iso(now), ...results } }];
