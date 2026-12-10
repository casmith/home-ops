// Renders the managed workflows for `n8n import:workflow`. Run by the
// init-workflows container: node render-workflows.js <in dir> <out dir>
//
// 1. Code nodes reference their source instead of embedding it: a jsCode of
//    "__INCLUDE__ common.js events.js" becomes those files, concatenated, read
//    from the input directory (the n8n-workflows ConfigMap, which carries the
//    .js files next to the .json). A missing file is an error.
// 2. Placeholders such as __OPENTODO_WEBHOOK_SECRET__ are replaced from env,
//    so git only holds the placeholder. A placeholder with no value is an
//    error, never a silently broken workflow.
//
// Only the .json files are written to the output directory, which is what
// gets imported.
"use strict";

const fs = require("fs");
const path = require("path");

const [inDir, outDir] = process.argv.slice(2);
const INCLUDE = "__INCLUDE__ ";
const SUBSTITUTIONS = {
  __OPENTODO_WEBHOOK_SECRET__: process.env.OPENTODO_WEBHOOK_SECRET,
};

const fail = (message) => {
  console.error(message);
  process.exit(1);
};

const inline = (file, node) => {
  const code = node.parameters && node.parameters.jsCode;
  if (typeof code !== "string" || !code.startsWith(INCLUDE)) return;
  node.parameters.jsCode = code
    .slice(INCLUDE.length)
    .trim()
    .split(/\s+/)
    .map((name) => {
      const source = path.join(inDir, name);
      if (!fs.existsSync(source)) {
        fail(`${file}: node "${node.name}" includes ${name}, which is missing`);
      }
      return fs.readFileSync(source, "utf8");
    })
    .join("");
};

for (const file of fs.readdirSync(inDir).filter((f) => f.endsWith(".json"))) {
  const workflow = JSON.parse(fs.readFileSync(path.join(inDir, file), "utf8"));
  for (const node of workflow.nodes || []) inline(file, node);

  let text = JSON.stringify(workflow, null, 2) + "\n";
  for (const [placeholder, value] of Object.entries(SUBSTITUTIONS)) {
    if (!text.includes(placeholder)) continue;
    if (!value) fail(`${file}: ${placeholder} is not set`);
    text = text.split(placeholder).join(JSON.stringify(value).slice(1, -1));
  }
  fs.writeFileSync(path.join(outDir, file), text);
  console.log(`rendered ${file}`);
}
