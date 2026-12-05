
// ---- OpenTodo webhook -> dailytrace: deletions, restores and snapshot ----
// Runs after "Verify and record" (creations, completions, reopens) and the
// task and project fetches, for every verified event:
//  1. Restores. A task.updated whose deleted_at goes back to empty, or a
//     project.updated that does the same for a project (bringing its tasks
//     back), undoes the deletion counted for that time.
//  2. Deletions, from current state (see deletionsFromState). This covers
//     task.deleted, project.deleted and anything missed. Idempotent.
//  3. Open, overdue and inbox snapshots, keyed per delivery, so a retry
//     de-duplicates.
// The response of this node is the webhook's response. A failure fails the
// delivery, and OpenTodo retries it.

const ev = $('Verify and record').first().json;
const tasks = stateTasks();
const delProjects = stateProjects();

const restores = [];
const undeleted = ev.changes && ev.changes.deleted_at;
if (undeleted && undeleted.from && !undeleted.to) {
  if (ev.event === 'task.updated' && ev.taskId) {
    const t = tasks.find((x) => x.id === ev.taskId);
    if (t && countable(t) && !t.completed_at && t.created_at) restores.push(...restoreItems(t, undeleted.from));
  } else if (ev.event === 'project.updated' && ev.projectId) {
    // The project's tasks come back with it, except ones deleted on their own.
    for (const t of tasks) {
      if (t.project_id === ev.projectId && countable(t) && !t.completed_at && !t.deleted_at && t.created_at) {
        restores.push(...restoreItems(t, undeleted.from));
      }
    }
  }
}

const deletions = await postBatch(this.helpers, [...restores, ...deletionsFromState(tasks, delProjects)]);
const counts = await recordSnapshots(this.helpers, tasks, delProjects, ev.snapshotAt,
  (metricKey) => `opentodo:snapshot:${metricKey}:delivery:${ev.delivery}`);

return [{ json: { ...ev, restores: restores.length / 2, deletions, snapshot: counts } }];
