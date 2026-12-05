
// ---- OpenTodo webhook -> dailytrace: backlog snapshot after each event ----
// Runs after "Verify and record" and "Get OpenTodo tasks", for every verified
// event, including edits that record no count. A changed due date, project or
// deletion can still move the open, overdue or inbox numbers. This keeps them
// live instead of up to 15 minutes old.
//
// The response of this node is the webhook's response. A failure here fails
// the delivery, and OpenTodo retries it. The counts are idempotent, and the
// snapshot keys are per delivery, so a retry re-sends the same keys.

const recorded = $('Verify and record').first().json;
const counts = await recordSnapshots(this.helpers, $input.first().json, recorded.snapshotAt,
  (metricKey) => `opentodo:snapshot:${metricKey}:delivery:${recorded.delivery}`);

return [{ json: { ...recorded, snapshot: counts } }];
