import json, sys, os
src, out = sys.argv[1], sys.argv[2]
common = open(os.path.join(src, "common.js")).read()
def code(name): return common + open(os.path.join(src, name)).read()
CRED = {"httpHeaderAuth": {"id": "OpenTodoRead0001", "name": "OpenTodo read token"}}
def tasks_node(x, query=""):
    return {"id": "get-tasks", "name": "Get OpenTodo tasks", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2,
            "position": [x, 0], "credentials": CRED,
            "parameters": {"url": "http://opentodo.default.svc.cluster.local:8080/api/v1/tasks" + query,
                           "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth", "options": {}}}
def codenode(id_, name, js, x):
    return {"id": id_, "name": name, "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [x, 0], "parameters": {"jsCode": js}}
def link(a, b): return {a: {"main": [[{"node": b, "type": "main", "index": 0}]]}}
wfs = {
 "opentodo-events-to-dailytrace.json": {
  "id": "OpenTodoEvents01", "name": "OpenTodo events -> dailytrace",
  "nodes": [
   {"id": "webhook", "name": "OpenTodo webhook", "type": "n8n-nodes-base.webhook", "typeVersion": 2, "position": [0, 0],
    "webhookId": "5b0c8f43-7a52-4e0b-9d0f-0d6c2f0e7a11",
    "parameters": {"httpMethod": "POST", "path": "opentodo", "responseMode": "lastNode", "options": {"rawBody": True}}},
   codenode("verify-record", "Verify and record", code("events.js"), 240),
   tasks_node(480), codenode("event-snapshot", "Record snapshots", code("event-snapshot.js"), 720)],
  "connections": {**link("OpenTodo webhook", "Verify and record"), **link("Verify and record", "Get OpenTodo tasks"),
                  **link("Get OpenTodo tasks", "Record snapshots")},
  # Subscribed to task.updated too (for Trash restores), so every edit runs
  # this workflow. Ask n8n to keep only failed runs. NOTE: n8n 3.4.1's CLI
  # import does not carry this into the published version (its history row
  # keeps only engineType), so successes are still saved for now. n8n's
  # default execution pruning (14 days / 10k runs) bounds the log anyway.
  "settings": {"executionOrder": "v1", "saveDataSuccessExecution": "none"}},
 "opentodo-backlog-to-dailytrace.json": {
  "id": "OpenTodoBacklog1", "name": "OpenTodo backlog snapshot -> dailytrace",
  "nodes": [
   {"id": "schedule", "name": "Every 15 minutes", "type": "n8n-nodes-base.scheduleTrigger", "typeVersion": 1.2, "position": [0, 0],
    "parameters": {"rule": {"interval": [{"field": "minutes", "minutesInterval": 15}]}}},
   tasks_node(240), codenode("snapshot", "Record snapshots", code("backlog.js"), 480)],
  "connections": {**link("Every 15 minutes", "Get OpenTodo tasks"), **link("Get OpenTodo tasks", "Record snapshots")}},
 "opentodo-backfill-to-dailytrace.json": {
  "id": "OpenTodoBackfil1", "name": "OpenTodo backfill -> dailytrace (manual)",
  "nodes": [
   {"id": "manual", "name": "When clicking 'Execute workflow'", "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1, "position": [0, 0], "parameters": {}},
   tasks_node(240, "?include_deleted=true"), codenode("backfill", "Backfill history", code("backfill.js"), 480)],
  "connections": {**link("When clicking 'Execute workflow'", "Get OpenTodo tasks"), **link("Get OpenTodo tasks", "Backfill history")}},
}
for fn, wf in wfs.items():
    wf.setdefault("settings", {"executionOrder": "v1"})
    with open(os.path.join(out, fn), "w") as f: json.dump(wf, f, indent=2); f.write("\n")
    print("wrote", fn)
