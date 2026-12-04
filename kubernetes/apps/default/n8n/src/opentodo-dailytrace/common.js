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
