#!/usr/bin/env python3
"""Move one app's ExternalSecrets from 1Password to Infisical.

    scripts/infisical-migrate.py kubernetes/apps/default/linkding           # plan only
    scripts/infisical-migrate.py kubernetes/apps/default/linkding --apply   # do it

For every ExternalSecret under the app directory that reads the
onepassword-connect store, this:

  1. works out which 1Password fields it uses (the {{ .field }} references in
     its template, or the `property` of its data entries);
  2. reads those fields from 1Password Connect, through a port-forward;
  3. renders the ExternalSecret's template with them and checks the result is
     byte-for-byte what the cluster is running now -- if 1Password has drifted
     from the live secret, it stops before writing anything;
  4. (--apply) copies them into the Infisical home-ops project, prod, one
     folder per 1Password item (/<item>/<field>), skipping fields that are
     already there with the same value and refusing ones that differ;
  5. (--apply) rewrites the ExternalSecrets to read `infisical` by
     `remoteRef.key: /<item>/<field>`, and makes the Flux Kustomizations that
     apply them depend on cluster-apps-external-secrets-infisical.

Secret values never reach stdout or stderr: they move through a private
temporary directory and are compared by hash. Anything the script does not
recognise stops it with exit code 1 and a reason, before any write. Without
--apply nothing is written anywhere.

Needs: kubectl with ./kubeconfig, the Infisical CLI logged in as a project
member (`infisical login --domain https://infisical.local.kalde.in`), PyYAML.
"""
import argparse
import base64
import glob
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import yaml

INFISICAL_DOMAIN = "https://infisical.local.kalde.in/api"
INFISICAL_PROJECT_ID = "4c83a7ae-a879-4bfa-8f35-b30c5fffe489"  # home-ops
INFISICAL_ENV = "prod"
OP_STORE = "onepassword-connect"
OP_VAULT = "home-ops"
NEW_STORE = "infisical"
OLD_DEP = "cluster-apps-external-secrets-stores"
NEW_DEP = "cluster-apps-external-secrets-infisical"

SIMPLE_REF = re.compile(r"\{\{\s*\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")

ROOT = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True).stdout.strip()
os.environ.setdefault("KUBECONFIG", os.path.join(ROOT, "kubeconfig"))
os.environ["INFISICAL_DOMAIN"] = INFISICAL_DOMAIN


class Refuse(Exception):
    """Something this script does not handle: a person has to look."""


def h(value):
    return hashlib.sha256(value.encode() if isinstance(value, str) else value).hexdigest()[:10]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# --------------------------------------------------------------- repo files


def split_docs(path):
    """A file's YAML documents as (text, parsed) pairs; joining the texts with
    '---\\n' gives the file back unchanged."""
    text = open(path).read()
    chunks = re.split(r"(?m)^---\n", text)
    if "---\n".join(chunks) != text:
        raise Refuse(f"{path}: cannot split documents cleanly")
    return [(c, yaml.safe_load(c) if c.strip() else None) for c in chunks]


def write_docs(path, chunks):
    with open(path, "w") as f:
        f.write("---\n".join(chunks))


def repo_yaml():
    for path in sorted(glob.glob(os.path.join(ROOT, "kubernetes/**/*.yaml"), recursive=True)):
        if ".sops." in path:
            continue
        try:
            docs = split_docs(path)
        except (yaml.YAMLError, Refuse):
            continue
        yield path, docs


def is_es(d):
    return isinstance(d, dict) and d.get("kind") == "ExternalSecret"


def is_flux_ks(d):
    return isinstance(d, dict) and d.get("kind") == "Kustomization" and str(d.get("apiVersion", "")).startswith("kustomize.toolkit.fluxcd.io/")


def es_store(d):
    return (d.get("spec") or {}).get("secretStoreRef", {}).get("name")


# -------------------------------------------------------- what an ES needs


def es_needs(es):
    """[(secretKey, item, field)] for an ExternalSecret, plus its items in
    dataFrom order (later ones win, as in external-secrets)."""
    spec = es["spec"]
    name = es["metadata"]["name"]
    data_from = spec.get("dataFrom") or []
    data = spec.get("data") or []
    template = (spec.get("target") or {}).get("template")
    if data_from and data:
        raise Refuse(f"{name}: has both data and dataFrom")
    for entry in data_from:
        if set(entry) != {"extract"} or set(entry["extract"]) != {"key"}:
            raise Refuse(f"{name}: dataFrom entry other than a plain extract: {entry}")
    for entry in data:
        ref = entry.get("remoteRef") or {}
        if set(ref) != {"key", "property"} or set(entry) != {"secretKey", "remoteRef"}:
            raise Refuse(f"{name}: data entry other than secretKey + remoteRef{{key, property}}: {entry}")
    if template:
        if template.get("templateFrom"):
            raise Refuse(f"{name}: uses templateFrom")
        for k, v in (template.get("data") or {}).items():
            rest = SIMPLE_REF.sub("", str(v))
            if "{{" in rest or "}}" in rest:
                raise Refuse(f"{name}: template value for {k} is more than {{{{ .field }}}} references")
    elif data_from:
        raise Refuse(f"{name}: dataFrom without a template copies every field of the item; do it by hand")
    if not data and not data_from:
        raise Refuse(f"{name}: reads nothing (no data, no dataFrom)")
    if data:
        return [(e["secretKey"], e["remoteRef"]["key"], e["remoteRef"]["property"]) for e in data], []
    refs = []
    for v in (template.get("data") or {}).values():
        for f in SIMPLE_REF.findall(str(v)):
            if f not in refs:
                refs.append(f)
    if not refs:
        raise Refuse(f"{name}: template references no fields")
    return refs, [e["extract"]["key"] for e in data_from]


# -------------------------------------------------------------- 1Password


class OnePassword:
    def __init__(self):
        self.pf = None

    def __enter__(self):
        token = run(["kubectl", "-n", "external-secrets", "get", "secret", "onepassword-connect-secret",
                     "-o", "jsonpath={.data.token}"], check=True).stdout
        self.token = base64.b64decode(token).decode().strip()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.pf = subprocess.Popen(["kubectl", "-n", "external-secrets", "port-forward", "svc/onepassword-connect",
                                    f"{port}:8080"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.base = f"http://127.0.0.1:{port}/v1"
        for _ in range(30):
            try:
                self.vault = [v for v in self.get("/vaults") if v["name"] == OP_VAULT][0]["id"]
                break
            except (OSError, IndexError):
                time.sleep(0.5)
        else:
            raise Refuse("cannot reach 1Password Connect through a port-forward")
        self.cache = {}
        return self

    def __exit__(self, *a):
        if self.pf:
            self.pf.terminate()
            self.pf.wait()

    def get(self, path):
        req = urllib.request.Request(self.base + path, headers={"Authorization": "Bearer " + self.token})
        return json.load(urllib.request.urlopen(req, timeout=10))

    def item(self, title):
        """{label: value} for an item, refusing duplicate labels (external-secrets would too)."""
        if title not in self.cache:
            found = self.get(f"/vaults/{self.vault}/items?filter=" + urllib.parse.quote(f'title eq "{title}"'))
            if len(found) != 1:
                raise Refuse(f"1Password item {title!r}: found {len(found)} items with that title")
            item = self.get(f"/vaults/{self.vault}/items/{found[0]['id']}")
            fields = {}
            for f in item.get("fields", []):
                label = f.get("label")
                if label in fields:
                    raise Refuse(f"1Password item {title!r}: field label {label!r} appears twice")
                fields[label] = f.get("value", "")
            self.cache[title] = fields
        return self.cache[title]


# --------------------------------------------------------------- Infisical


def infisical_folder(item):
    """{key: value} in /<item>, or None if the folder does not exist."""
    r = run(["infisical", "secrets", "--projectId", INFISICAL_PROJECT_ID, "--env", INFISICAL_ENV,
             "--path", f"/{item}", "-o", "json", "--silent"])
    if r.returncode != 0:
        if "was not found" in r.stdout + r.stderr:
            return None
        raise Refuse(f"Infisical: listing /{item} failed (logged in? `infisical login --domain {INFISICAL_DOMAIN[:-4]}`)")
    return {s["secretKey"]: s["secretValue"] for s in json.loads(r.stdout)}


def infisical_write(item, values, tmp):
    if infisical_folder(item) is None:
        r = run(["infisical", "secrets", "folders", "create", "--name", item, "--path", "/",
                 "--projectId", INFISICAL_PROJECT_ID, "--env", INFISICAL_ENV])
        if r.returncode != 0:
            raise Refuse(f"Infisical: creating folder /{item} failed")
    args = []
    for i, (field, value) in enumerate(sorted(values.items())):
        path = os.path.join(tmp, f"v{i}")
        with open(path, "w") as f:
            f.write(value)
        args.append(f"{field}=@{path}")
    r = run(["infisical", "secrets", "set", *args, "--projectId", INFISICAL_PROJECT_ID, "--env", INFISICAL_ENV,
             "--path", f"/{item}"])
    if r.returncode != 0:
        raise Refuse(f"Infisical: setting {sorted(values)} in /{item} failed")


# ------------------------------------------------------------- live state


def live_es():
    r = run(["kubectl", "get", "externalsecret", "-A", "-o", "json"], check=True)
    out = {}
    for es in json.loads(r.stdout)["items"]:
        out.setdefault(es["metadata"]["name"], []).append(es)
    return out


def live_secret(ns, name):
    r = run(["kubectl", "-n", ns, "get", "secret", name, "-o", "json"])
    if r.returncode != 0:
        return None
    return {k: base64.b64decode(v) for k, v in (json.loads(r.stdout).get("data") or {}).items()}


# ---------------------------------------------------------------- rewrites


def block(lines, start):
    """End index of the indented block that starts with the key line `start`."""
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or len(lines[end]) - len(lines[end].lstrip()) > indent):
        end += 1
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return end


def rewrite_es(text, entries):
    """entries: [(secretKey, item, field)]."""
    lines = text.split("\n")
    store = [i for i, l in enumerate(lines) if l.strip() == f"name: {OP_STORE}"]
    if len(store) != 1:
        raise Refuse("cannot find the store name line")
    lines[store[0]] = lines[store[0]].replace(OP_STORE, NEW_STORE)
    keys = [i for i, l in enumerate(lines) if l in ("  dataFrom:", "  data:")]
    if len(keys) != 1:
        raise Refuse("cannot find exactly one spec-level data/dataFrom line")
    start = keys[0]
    end = block(lines, start)
    new = ["  data:"]
    for secret_key, item, field in entries:
        new += [f"    - secretKey: {secret_key}", "      remoteRef:", f"        key: /{item}/{field}"]
    lines[start:end] = new
    return "\n".join(lines)


def rewrite_ks(text, keep_old):
    lines = text.split("\n")
    if any(l.strip() == f"- name: {NEW_DEP}" for l in lines):
        return text
    dep = [i for i, l in enumerate(lines) if l == "  dependsOn:"]
    if len(dep) > 1:
        raise Refuse("more than one dependsOn")
    if not dep:
        spec = [i for i, l in enumerate(lines) if l == "spec:"]
        if len(spec) != 1:
            raise Refuse("cannot find spec:")
        lines[spec[0] + 1:spec[0] + 1] = ["  dependsOn:", f"    - name: {NEW_DEP}", "      namespace: flux-system"]
        return "\n".join(lines)
    start = dep[0]
    end = block(lines, start)
    old = [i for i in range(start, end) if lines[i].strip() == f"- name: {OLD_DEP}"]
    if old and not keep_old:
        lines[old[0]] = lines[old[0]].replace(OLD_DEP, NEW_DEP)
        return "\n".join(lines)
    item = [l for l in lines[start + 1:end] if l.lstrip().startswith("- ")]
    if not item:
        raise Refuse("dependsOn has no list items")
    pad = " " * (len(item[0]) - len(item[0].lstrip()))
    lines[end:end] = [f"{pad}- name: {NEW_DEP}", f"{pad}  namespace: flux-system"]
    return "\n".join(lines)


def check_es_rewrite(old, new, entries):
    """The rewritten ExternalSecret differs from the old only where intended."""
    expect = json.loads(json.dumps(old))
    expect["spec"]["secretStoreRef"]["name"] = NEW_STORE
    expect["spec"].pop("dataFrom", None)
    expect["spec"]["data"] = [{"secretKey": s, "remoteRef": {"key": f"/{i}/{f}"}} for s, i, f in entries]
    if new != expect:
        raise Refuse(f"{old['metadata']['name']}: rewrite did not come out as intended")


def check_ks_rewrite(old, new):
    a = json.loads(json.dumps(old))
    b = json.loads(json.dumps(new))
    deps_a = [d for d in a["spec"].pop("dependsOn", []) if d["name"] != OLD_DEP]
    deps_b = [d for d in b["spec"].pop("dependsOn", []) if d["name"] != OLD_DEP]
    if a != b or [d for d in deps_b if d["name"] != NEW_DEP] != deps_a or not any(d["name"] == NEW_DEP for d in deps_b):
        raise Refuse(f"{old['metadata']['name']}: Kustomization rewrite did not come out as intended")


# -------------------------------------------------------------------- main


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("app_dir", help="e.g. kubernetes/apps/default/linkding")
    ap.add_argument("--apply", action="store_true", help="write to Infisical and the repo (default: plan only)")
    args = ap.parse_args()
    app_dir = os.path.realpath(args.app_dir)
    if not os.path.isdir(app_dir) or not app_dir.startswith(os.path.join(ROOT, "kubernetes", "apps") + os.sep):
        print(f"not an app directory under kubernetes/apps: {args.app_dir}", file=sys.stderr)
        return 2

    all_files = dict(repo_yaml())
    targets = []  # (path, doc index, es)
    for path, docs in all_files.items():
        if not path.startswith(app_dir + os.sep):
            continue
        for i, (_, d) in enumerate(docs):
            if is_es(d) and es_store(d) == OP_STORE:
                targets.append((path, i, d))
    if not targets:
        print("RESULT: nothing to do -- no ExternalSecret under this directory reads onepassword-connect")
        return 0

    live = live_es()
    plan = []      # (path, idx, es, entries, ns, target)
    copy = {}      # item -> {field: value}
    with OnePassword() as op:
        for path, idx, es in targets:
            name = es["metadata"]["name"]
            refs, items = es_needs(es)
            if items:
                entries = []
                for field in refs:
                    have = [it for it in items if field in op.item(it)]
                    if not have:
                        raise Refuse(f"{name}: field {field!r} is in none of {items}")
                    if len(have) > 1:
                        print(f"  note: {name}: {field!r} is in {have}; using {have[-1]!r}, as external-secrets does")
                    entries.append((field, have[-1], field))
            else:
                entries = refs
                for _, item, field in entries:
                    if field not in op.item(item):
                        raise Refuse(f"{name}: field {field!r} is not in item {item!r}")
            for _, item, field in entries:
                value = op.item(item)[field]
                if "${" in value:
                    raise Refuse(f"{item}.{field}: value contains '${{', which Infisical would expand")
                copy.setdefault(item, {})[field] = value

            cands = [e for e in live.get(name, []) if e["spec"]["secretStoreRef"]["name"] == OP_STORE]
            # metadata.namespace only breaks ties: a parent kustomization's
            # `namespace:` overrides it (paperless/wallabag backups say media
            # and run in default).
            if len(cands) > 1 and es["metadata"].get("namespace"):
                cands = [e for e in cands if e["metadata"]["namespace"] == es["metadata"]["namespace"]]
            if len(cands) != 1:
                raise Refuse(f"{name}: found {len(cands)} matching live ExternalSecrets reading {OP_STORE}")
            ns = cands[0]["metadata"]["namespace"]
            target = (es["spec"].get("target") or {}).get("name") or name
            plan.append((path, idx, es, entries, ns, target))

        # The live secret must be what these values render to, or 1Password has drifted.
        for path, idx, es, entries, ns, target in plan:
            live_data = live_secret(ns, target)
            if live_data is None:
                raise Refuse(f"{ns}/{target}: live secret not found")
            values = {s: op.item(i)[f] for s, i, f in entries}
            template = (es["spec"].get("target") or {}).get("template")
            if template and template.get("data"):
                want = {}
                for k, v in (template.get("data") or {}).items():
                    v = str(v).lower() if isinstance(v, bool) else str(v)
                    want[k] = SIMPLE_REF.sub(lambda m: values[m.group(1)], v)
            else:
                want = values
            for k, v in want.items():
                if k not in live_data:
                    raise Refuse(f"{ns}/{target}: live secret has no key {k}")
                if h(v) != h(live_data[k]):
                    raise Refuse(f"{ns}/{target}: key {k} from 1Password ({h(v)}) differs from the live secret "
                                 f"({h(live_data[k])}); 1Password has drifted, a person must decide which is right")

    # What Infisical already has.
    writes = {}
    for item, fields in copy.items():
        existing = infisical_folder(item) or {}
        for field, value in fields.items():
            if field in existing:
                if h(existing[field]) != h(value):
                    raise Refuse(f"Infisical /{item}/{field} already exists with a different value "
                                 f"({h(existing[field])} vs {h(value)})")
            else:
                writes.setdefault(item, {})[field] = value

    rel = lambda p: os.path.relpath(p, ROOT)

    # Flux Kustomizations that apply these files.
    migrated = {(p, i) for p, i, *_ in plan}
    ks_docs = [(p, i, d) for p, docs in all_files.items() for i, (_, d) in enumerate(docs) if is_flux_ks(d)]
    ks_plan = {}
    for path, *_ in plan:
        best = None
        for kp, ki, kd in ks_docs:
            kpath = os.path.normpath(os.path.join(ROOT, kd["spec"].get("path", "")))
            if path.startswith(kpath + os.sep) and (best is None or len(kpath) > len(best[3])):
                best = (kp, ki, kd, kpath)
        if not best:
            raise Refuse(f"{path}: no Flux Kustomization applies this file")
        kp, ki, kd, kpath = best
        still_op = any(is_es(d) and es_store(d) == OP_STORE and (p, j) not in migrated
                       for p, docs in all_files.items() if p.startswith(kpath + os.sep)
                       for j, (_, d) in enumerate(docs))
        ks_plan[(kp, ki)] = (kd, still_op)

    print("Plan:")
    for path, idx, es, entries, ns, target in plan:
        print(f"  ExternalSecret {ns}/{es['metadata']['name']} ({rel(path)}): {len(entries)} field(s) -> infisical")
    for item, fields in sorted(copy.items()):
        new = sorted(writes.get(item, {}))
        have = sorted(set(fields) - set(new))
        print(f"  Infisical /{item}: write {new or 'nothing'}" + (f"; already there, same value: {have}" if have else ""))
    for (kp, ki), (kd, still_op) in ks_plan.items():
        print(f"  Flux Kustomization {kd['metadata']['name']} ({rel(kp)}): depend on {NEW_DEP}"
              + (f" (keeps {OLD_DEP}: other ExternalSecrets under it still read 1Password)" if still_op else ""))
    print("  Checked: rendered from 1Password == live secret, for every key")
    elsewhere = sorted({f"{d['metadata']['name']} ({rel(p)})"
                        for p, docs in all_files.items() for j, (_, d) in enumerate(docs)
                        if is_es(d) and es_store(d) == OP_STORE and (p, j) not in migrated
                        and set(copy) & ({e["extract"]["key"] for e in d["spec"].get("dataFrom") or []}
                                         | {e["remoteRef"]["key"] for e in d["spec"].get("data") or []})})
    if elsewhere:
        print("  Still reading these 1Password items from other apps (keep the items until those move):")
        for e in elsewhere:
            print(f"    {e}")

    if not args.apply:
        print("RESULT: plan OK -- rerun with --apply to make these changes")
        return 0

    tmp = tempfile.mkdtemp(prefix="infisical-migrate-")
    try:
        os.chmod(tmp, 0o700)
        for item, values in writes.items():
            infisical_write(item, values, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for item, fields in copy.items():
        now = infisical_folder(item) or {}
        for field, value in fields.items():
            if field not in now or h(now[field]) != h(value):
                raise Refuse(f"Infisical /{item}/{field}: not there with the expected value after writing")
    print("  Infisical: written and read back, hashes match")

    edits = {}
    for path, idx, es, entries, ns, target in plan:
        chunks = edits.setdefault(path, [c for c, _ in split_docs(path)])
        chunks[idx] = rewrite_es(chunks[idx], entries)
        check_es_rewrite(es, yaml.safe_load(chunks[idx]), entries)
    for (kp, ki), (kd, still_op) in ks_plan.items():
        chunks = edits.setdefault(kp, [c for c, _ in split_docs(kp)])
        chunks[ki] = rewrite_ks(chunks[ki], still_op)
        check_ks_rewrite(kd, yaml.safe_load(chunks[ki]))
    for path, chunks in edits.items():
        write_docs(path, chunks)
    for path, idx, es, entries, ns, target in plan:
        doc = yaml.safe_load(split_docs(path)[idx][0])
        # A file may declare a namespace the parent kustomization overrides (the
        # paperless/wallabag backups say media and run in default); the dry run
        # goes to the live namespace, so match the doc to it. Dry-run input only:
        # the file on disk keeps whatever it declared, as Flux re-renders it.
        doc.setdefault("metadata", {})["namespace"] = ns
        r = run(["kubectl", "apply", "--dry-run=server", "-n", ns, "-f", "-"], input=yaml.safe_dump(doc))
        if r.returncode != 0:
            raise Refuse(f"{rel(path)}: server dry run failed: {r.stderr.strip()}")
    print(f"  Repo: rewrote {', '.join(rel(p) for p in edits)}; server dry run passed")
    print("RESULT: applied OK -- review `git diff`, then commit and open the PR")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Refuse as e:
        print(f"RESULT: STOPPED -- {e}", file=sys.stderr)
        sys.exit(1)
