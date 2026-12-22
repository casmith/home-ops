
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
const project = body.data && body.data.project;
// Taken before the next node fetches the task list; see recordSnapshots.
const snapshotAt = Date.now();
const task = body.data && body.data.task;
const out = [];

// Same key as the backfill, so a completion is only ever counted once.
const completion = (t) => increment('tasks.completed', t.completed_at, 1,
  `opentodo:completed:${t.id}:${t.completed_at}`);

if (task && countable(task)) {
  switch (body.event) {
    case 'task.created':
      out.push(increment('tasks.created', task.created_at, 1, `opentodo:created:${task.id}`));
      // Completing a repeating task creates an already-completed record of that
      // occurrence. OpenTodo sends one event per task and "created" wins, so no
      // task.completed follows. The same goes for a task logged as done.
      if (task.completed_at) out.push(completion(task));
      break;
    case 'task.completed':
      if (task.completed_at) out.push(completion(task));
      break;
    case 'task.reopened': {
      // Undo the completion on the day it was counted, so that day nets to 0.
      const was = body.changes && body.changes.completed_at && body.changes.completed_at.from;
      if (was) {
        out.push(increment('tasks.completed', was, -1, `opentodo:reopened:${task.id}:${was}`));
      }
      break;
    }
    // task.deleted and Trash restores (task.updated with deleted_at going
    // back to empty) are handled in "Record snapshots", which sees the task
    // list and the projects and so also covers project deletions. Other
    // edits record no count here.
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

return [{ json: {
  ok: true,
  delivery: body.id,
  event: body.event,
  recorded: results,
  snapshotAt,
  // For "Record snapshots": restores are recognised from these.
  changes: body.changes || null,
  taskId: (task && task.id) || null,
  projectId: (project && project.id) || null,
} }];
