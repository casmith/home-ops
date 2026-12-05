
// ---- OpenTodo webhook -> dailytrace ----
// Any throw fails the execution, n8n answers 500 and OpenTodo retries the
// delivery with backoff. So: throw on a bad signature or a dailytrace error,
// return normally (200) for events we deliberately ignore. OpenTodo disables
// a webhook after 20 consecutive failed deliveries.

// Rendered in by the n8n init container from 1Password (opentodo/WEBHOOK_SECRET);
// git only ever holds the placeholder.
const SECRET = '__OPENTODO_WEBHOOK_SECRET__';
const TOLERANCE_S = 300;

const item = $input.first();
const headers = item.json.headers || {};
const raw = (await this.helpers.getBinaryDataBuffer(0, 'data')).toString('utf8');

const ts = String(headers['x-opentodo-timestamp'] || '');
const sig = String(headers['x-opentodo-signature'] || '');
const expected = 'v1=' + crypto.createHmac('sha256', SECRET).update(`${ts}.`).update(raw).digest('hex');
const a = Buffer.from(sig);
const b = Buffer.from(expected);
if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) {
  throw new Error('invalid X-OpenTodo-Signature');
}
if (!/^\d+$/.test(ts) || Math.abs(Date.now() / 1000 - Number(ts)) > TOLERANCE_S) {
  throw new Error('stale X-OpenTodo-Timestamp');
}

const body = JSON.parse(raw);
// Taken before the next node fetches the task list; see recordSnapshots.
const snapshotAt = Date.now();
const task = body.data && body.data.task;
const out = [];

if (task && countable(task)) {
  switch (body.event) {
    case 'task.created':
      out.push(increment('tasks.created', task.created_at, 1, `opentodo:created:${task.id}`));
      break;
    case 'task.completed':
      if (task.completed_at) {
        out.push(increment('tasks.completed', task.completed_at, 1,
          `opentodo:completed:${task.id}:${task.completed_at}`));
      }
      break;
    case 'task.reopened': {
      // Undo the completion on the day it was counted, so that day nets to 0.
      const was = body.changes && body.changes.completed_at && body.changes.completed_at.from;
      if (was) {
        out.push(increment('tasks.completed', was, -1, `opentodo:reopened:${task.id}:${was}`));
      }
      break;
    }
    case 'task.deleted':
      // Only pruning open work counts. Deleting a completed task is tidying
      // up: it is not removed backlog, and the completion stays counted.
      if (task.deleted_at && !task.completed_at) {
        out.push(increment('tasks.deleted', task.deleted_at, 1,
          `opentodo:deleted:${task.id}:${task.deleted_at}`));
      }
      break;
    case 'task.updated': {
      // OpenTodo reports a restore from the Trash as task.updated with
      // deleted_at going from a time back to empty. Undo that deletion on the
      // day it was counted. Every other edit is ignored (200, nothing written).
      const del = body.changes && body.changes.deleted_at;
      if (del && del.from && !del.to && !task.completed_at) {
        out.push(increment('tasks.deleted', del.from, -1, `opentodo:restored:${task.id}:${del.from}`));
      }
      break;
    }
  }
}

const results = [];
for (const { idempotencyKey, event } of out) {
  const res = await this.helpers.httpRequest({
    method: 'POST',
    url: `${DAILYTRACE}/events`,
    headers: { 'Idempotency-Key': idempotencyKey },
    body: event,
    json: true,
  });
  results.push({ metricKey: event.metricKey, value: event.payload.value, idempotent: !!(res && res.idempotent) });
}

return [{ json: { ok: true, delivery: body.id, event: body.event, recorded: results, snapshotAt } }];
