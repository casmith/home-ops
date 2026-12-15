# Moving an app's secrets from 1Password to Infisical

Apps get their Kubernetes secrets from `ExternalSecret`s. We are moving them
from the `onepassword-connect` store to the `infisical` store, one app per pull
request. `scripts/infisical-migrate.py` does all of the work; this page is how
to drive it.

## Rules

- **Never print, log, echo, `cat` or copy a secret value.** Not from
  Kubernetes, 1Password or Infisical, not to "check" anything. The script
  compares values by hash; that is the only check needed.
- **Never edit an `ExternalSecret` or `ks.yaml` by hand.** If the script
  cannot do an app, stop and report; do not work around it.
- **Never merge a pull request**, and never push to `main`.
- **One app per branch and pull request.**
- If any step does not go exactly as written here, stop and report what
  happened, with the script's output.

## Before you start

You need `kubectl` (the repo's `./kubeconfig` is used automatically) and the
Infisical CLI logged in. Check it with:

```sh
infisical secrets --projectId 4c83a7ae-a879-4bfa-8f35-b30c5fffe489 --env prod --path / --silent >/dev/null && echo logged-in
```

If that does not print `logged-in`, stop and ask the person to run
`infisical login --domain https://infisical.local.kalde.in`.

## Steps, for one app

The app directory is `kubernetes/apps/<namespace>/<app>`, or
`kubernetes/apps/<namespace>` when the namespace is the whole app
(invoiceninja, discountbandit). The issue names it.

1. Start from an up-to-date `main` on a new branch:

   ```sh
   git checkout main && git pull
   git checkout -b <app>-infisical
   ```

2. Plan. This writes nothing:

   ```sh
   scripts/infisical-migrate.py <app-dir>
   ```

   The last line must be `RESULT: plan OK`. If it is `RESULT: STOPPED`, stop
   here and report the whole output on the issue. Do not try to fix it.

3. Apply:

   ```sh
   scripts/infisical-migrate.py <app-dir> --apply
   ```

   The last line must be `RESULT: applied OK`. Anything else: stop and report.
   Running it again after an interruption is safe.

4. Check the change is only what it should be:

   ```sh
   git status --short
   git diff
   ```

   Only `externalsecret.yaml` / `ks.yaml` files (or other `.yaml` files the
   script named on its `Repo: rewrote` line) under the app directory may have
   changed. In each `ExternalSecret`, the store name went from
   `onepassword-connect` to `infisical` and `dataFrom`/`data` became a `data:`
   list of `/<item>/<field>` keys. In each `ks.yaml`, a dependency on
   `cluster-apps-external-secrets-infisical` was added. If you see anything
   else, stop and report.

5. Commit, push and open the pull request:

   ```sh
   git add <the files from git status>
   git commit -m "feat(<app>): read secrets from Infisical"
   git push -u origin <app>-infisical
   gh pr create --title "feat(<app>): read secrets from Infisical" --body "<body>"
   ```

   The body: `Closes #<issue>`, then the script's `Plan:` section from step 3
   pasted as a code block. It contains names and hashes only, never values.

6. Comment on the issue with the pull request link. Then stop: a person
   merges it and checks the app.
