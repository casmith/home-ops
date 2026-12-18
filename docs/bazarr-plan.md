# Bazarr Implementation Plan

Automated subtitle downloads for Sonarr/Radarr libraries, deployed via Flux into the
`media` namespace following existing repo conventions.

Status: **implemented** (manifests written 2026-12-17; one-time UI runbook in §3.4 remains)

---

## 1. Goal & Requirements

- Deploy **Bazarr** to automatically fetch subtitles for the TV (`/tv`) and movie
  (`/movies`) libraries.
- **Correctness guarantee**: subtitles must match the exact cut of media that
  Sonarr/Radarr are managing — no out-of-sync subs.
- Follow existing repo patterns (app-template chart, Infisical secrets,
  Authentik forward-auth, NFS mounts, Homepage annotations).

---

## 2. Research Findings

### 2.1 How Bazarr guarantees correct matching (the key question)

Bazarr never guesses by filename alone. The identification flow is:

1. Bazarr polls **Sonarr/Radarr APIs** (`/api/v3/series`, `/api/v3/movie` and their
   episode/movie files) on a scheduler (default: every 2 hours; manual sync from the
   dashboard).
2. For each episode/movie it knows the Sonarr/Radarr-assigned identity
   (`seriesTitle`, absolute/scene numbering, `imdbId`, `tvdbId`, release name).
3. Subtitle providers are queried with that identity. Providers return matches with
   **FPS and frame-rate metadata**; Bazarr scores each candidate and can reject
   anything that doesn't align (e.g. 23.976 vs 25 fps mismatch).
4. Bazarr writes the subtitle **next to the media file** using the same naming
   scheme as the video file, or embeds it into the container (mkv/MP4) — embedded
   subs can't drift out of sync with the file because they live inside it.

**Implications for us:**

| Concern | Mitigation |
|---|---|
| Path mapping (Bazarr must see files at the same paths Sonarr/Radarr report) | Mount NFS shares at **exactly** `/tv` and `/movies` — same container paths as sonarr/radarr helmreleases. This is the #1 cause of "subtitles not found / wrong file" reports. |
| Wrong release cut (e.g. different encode/release group) | Bazarr matches on identity from Sonarr/Radarr, and re-matches per file. Avoid manual overrides; let sync drive it. |
| FPS mismatches | Enable Bazarr's FPS filtering and set desired FPS to match library norms; enable "prefer matching release" scoring. |
| Single-file vs multi-file episodes | Configure Bazarr's "series folder" handling to match Sonarr's structure (one file per episode dir). |
| Stale data | Keep scheduler intervals reasonable (episodes: hourly; movies: daily is fine). |

### 2.2 Version / image compatibility

- **Bazarr**: active project (github.com/morpheus65535/bazarr), Python, latest
  releases in 2026. Image: `ghcr.io/home-operations/bazarr` (same home-operations
  image org we already use for sonarr/radarr). Version ~1.6.x line as of late 2026.
- **Sonarr v5 / Radarr v7**: Bazarr tracks the new arr versions; current Bazarr
  releases support the v5/v7 API surface we're running
  (sonarr `5.0.0.3119`, radarr `7.1.0.10948`). Bazarr uses the standard
  `/api/v3` + `/api/v1` endpoints; no special config needed beyond the API key.
  *(Verify against the Bazarr changelog at deploy time in case of drift.)*
- **Helm chart**: no official Bazarr chart — use the same `bjw-s-labs/app-template`
  chart we already use for sonarr/radarr/seerr, pinning the OCI chart version we
  already track (`5.3.0`, see `kubernetes/apps/media/sonarr/app/ocirepository.yaml`).

### 2.3 Auth — fits our Authentik setup perfectly

Bazarr (current versions) supports **OpenID Connect authentication** natively
(wiki.bazarr.media → Additional Configuration → OpenID Connect). Two options:

1. **Forward-auth (recommended — matches sonarr/radarr pattern)**: Authentik
   outpost proxy in front, `BAZARR__AUTH__METHOD` not needed; Bazarr runs with
   auth disabled/localhost and the outpost handles login. Identical to how
   sonarr/radarr are exposed (`sonarr-auth` HttpRoute + outpost). No OIDC client
   registration needed in Bazarr's config DB.
2. **Native OIDC in Bazarr**: register a Bazarr OAuth2/OIDC provider in Authentik,
   point Bazarr at Authentik's issuer URL. More moving parts (client secret in
   Infisical, Bazarr config stored in its own DB/config volume, callback URL
   allow-listing).

Given the repo already has forward-auth blueprints for sonarr/radarr
(`kubernetes/apps/security/authentik/app/blueprints/forward-auth.yaml`), **option 1
is decided** — Bazarr runs with no native auth; the outpost handles login. Bazarr's
API calls from providers use the Bazarr-side API key, unaffected by forward-auth
(outpost must allow the API path — same handling as sonarr/radarr's `/api`
exclusions).

### 2.4 Storage

NFS at `192.168.10.3` (Synology), consistent with sonarr/radarr:

| Purpose | NFS path | Container path |
|---|---|---|
| TV library | `/volume2/share/videos/tv` | `/tv` |
| Movies library | `/volume2/share/videos/movies` | `/movies` |
| Bazarr config | `/volume1/cluster/bazarr` | `/config` |

- Config must live on NFS (`/volume1/cluster/bazarr`) like sonarr/radarr configs —
  Bazarr's SQLite DB + downloaded subtitles cache.
- Bazarr writes subtitles next to media files, so it needs **write access to the
  TV/movies NFS exports** (sonarr/radarr already have this; same uid/gid model).
- Do **not** mount the `/tv-archive` (`/volume1/share2/tv`) share unless we want
  subs for archived content — Bazarr only manages what Sonarr reports, and
  archive content is outside Sonarr's active library. Skip it initially.
- Downloads mount (`/downloads`) is **not needed** by Bazarr.

### 2.5 Secrets — **none needed** (verified at implementation time)

Bazarr's Python config (Dynaconf) is initialized **without an `envvar_prefix`**, so
`BAZARR__*` env vars are *not* loaded into settings. Verified against the full
`config.py` of the running version:

- The **only** env var the home-operations image consumes is `BAZARR__PORT` (read by
  the entrypoint as `bazarr.py --port`).
- `BAZARR__AUTH__METHOD: External` (used by Mafyuh and some guides) is a **no-op** in
  Bazarr — and `External` isn't even a valid `auth.type` (only `None|basic|form|oidc`,
  default `None`). Sonarr/Radarr genuinely read their `SONARR__*`/`RADARR__*` env;
  Bazarr does not.
- `general.use_sonarr`/`use_radarr` default to False, so the *arr connections and
  OpenSubtitles credentials **must be configured once in the UI** (§3.4) and are
  persisted on the NFS config volume.

Consequences: **no ExternalSecret, no Infisical entries, no envFrom** for bazarr.
This also removes the ks.yaml `dependsOn` on Infisical/ESO that sonarr/radarr need.

### 2.6 Security context / runtime

Mirror sonarr/radarr:

- `runAsUser: 1026`, `runAsGroup: 65537`, `fsGroup: 65537`,
  `supplementalGroups: [100]` (users/groups PIDs per repo convention).
- `TZ: America/Chicago`.
- No init container needed (Bazarr uses SQLite, not Postgres — unlike
  sonarr/radarr which use the postgres-init pattern).
- Resources: modest (Bazarr is lightweight) — requests 100m/256Mi, limits
  500m/512Mi (tune after observing).

---

## 3. Implementation Plan

### 3.1 New files (as implemented)

```
kubernetes/apps/media/bazarr/
├── ks.yaml                    # Flux Kustomization — no dependsOn (NFS-only config,
│                              #   no secrets, no PVC); healthChecks on the HelmRelease
└── app/
    ├── kustomization.yaml
    ├── ocirepository.yaml     # bjw-s-labs app-template chart, tag 5.3.0 (same as sonarr/radarr)
    ├── helmrelease.yaml       # image ghcr.io/home-operations/bazarr:1.6.3, BAZARR__PORT=6767,
    │                          #   strategy Recreate (SQLite on NFS), mounts /config /tv /movies,
    │                          #   securityContext per §2.6, no probes (repo convention for media apps)
    └── httproute.yaml         # bazarr-auth: internal-only (internal gateway), bazarr.kalde.in → authentik-server (+ Homepage annotations)
```

No `externalsecret.yaml` (§2.5) and no init container (SQLite, not Postgres).

### 3.2 Files to modify (as implemented)

| File | Change |
|---|---|
| `kubernetes/apps/media/kustomization.yaml` | added `./bazarr/ks.yaml` |
| `kubernetes/apps/security/authentik/app/blueprints/forward-auth.yaml` | added `provider-bazarr` + `app-bazarr` entries (external `https://bazarr.kalde.in`, internal `http://bazarr.media.svc.cluster.local:6767` — port required since bazarr doesn't listen on 80) and `- !KeyOf provider-bazarr` in the outpost providers list |
| Homepage | handled by `gethomepage.dev/*` annotations on `bazarr-auth` (same pattern as sonarr); icon `bazarr.png` |
| Infisical | **no changes needed** (§2.5) |

### 3.3 HelmRelease (implemented — see `kubernetes/apps/media/bazarr/app/helmrelease.yaml`)

Key values as built:

- `controllers.bazarr`: `strategy: Recreate` (SQLite on NFS), pod securityContext
  `1026/65537/65537` + `fsGroupChangePolicy: OnRootMismatch` + `supplementalGroups: [100]`
  (the image defaults to `nobody:nogroup`, but must share sonarr/radarr's UID/GID to
  read/write the same NFS shares).
- Container: `ghcr.io/home-operations/bazarr:1.6.3`, env `TZ` + `BAZARR__PORT: 6767`
  (the only env var the entrypoint reads). Resources 100m/256Mi → 500m/512Mi.
- `service.app` port `http: 6767` (single service ⇒ Service named `bazarr`, so the
  outpost's `internal_host` needs the explicit `:6767`).
- `persistence`: `config` → `/volume1/cluster/bazarr` → `/config`; `tv` →
  `/volume2/share/videos/tv` → `/tv`; `movies` → `/volume2/share/videos/movies` → `/movies`.

### 3.4 Post-deploy UI configuration (one-time runbook)

Bazarr settings live only in its config DB on NFS (§2.5), so this is required once
after the first deploy. UI: `https://bazarr.kalde.in` (Authentik login).

1. **Settings → Sonarr**: hostname `sonarr`, port `80`, API key from Sonarr
   (Settings → General) or Infisical. Bazarr will reach it at
   `http://sonarr.media.svc.cluster.local`.
2. **Settings → Radarr**: same, `http://radarr.media.svc.cluster.local`; API key from
   Radarr (Settings → General) — `/radarr/RADARR__API_KEY` already exists in Infisical.
3. **Settings → Languages**: English-only profile.
4. **Settings → Providers**: enable OpenSubtitles only (add others later once
   stable). Credentials entered in the UI, persisted on the config volume.
5. **Settings → Subtitles**:
   - Sidecar `.srt` only — embedding disabled (decision 2026-12-17).
   - Set desired FPS behavior; enable upgrade/refill policies per preference.
6. **Settings → General/Scheduler**: leave episode sync hourly, movie sync daily.
7. **Manual sync**: Dashboard → resync Sonarr/Radarr, then verify a few known
   episodes got the right subs (spot-check one per series/movie).
8. **Homepage** widget/annotation already handled via annotations.

### 3.5 Verification checklist (the "no out-of-sync subs" guarantee)

- [ ] `bazarr.media.svc.cluster.local:6767` reachable from cluster; internal
      route `https://bazarr.kalde.in` (internal gateway) behind Authentik works;
      host does NOT resolve/reply on the external gateway.
- [ ] Bazarr sees Sonarr series + Radarr movies counts matching the *arr UIs
      (proves API connection + path mapping are right).
- [ ] Subtitle files appear **next to** the video files on the NFS shares with
      matching filenames.
- [ ] Spot-check 2–3 episodes: subtitle FPS/mux timing matches playback (no
      progressive drift). Bazarr's per-episode match score should be high.
- [ ] Confirm no subs written into `/tv-archive` or `/downloads`.
- [ ] Flux healthcheck green; restart pod once to confirm config persists on NFS.

---

## 4. Decisions (confirmed 2026-12-17)

1. **Auth**: Authentik forward-auth outpost (matches sonarr/radarr pattern).
   **Exposure: internal-only** (decision 2026-12-17) — `bazarr-auth` attaches to
   the internal gateway only, unlike sonarr/radarr which are also on the external
   gateway. The Authentik provider's `external_host` stays `https://bazarr.kalde.in`
   (redirect URLs); the host just isn't served externally.
2. **Format**: sidecar `.srt` files next to media only — no embedding.
3. **Languages**: English-only profile.
4. **Providers**: OpenSubtitles only initially; add others once stable.
5. **Image pin**: `ghcr.io/home-operations/bazarr:1.6.3` (verified on GHCR). 1.6.x
   required: the 1.1.1–1.5.6 auth-bypass→RCE chain is fixed in 1.6.0, and
   CVE-2026-61826 needs ≥1.5.7-beta.14. Verified compatible with Sonarr v5 /
   Radarr v7 APIs.

---

## 5. Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Path mismatch between Bazarr and *arr reports | Mount at identical `/tv`, `/movies` container paths; verify counts after deploy |
| ~~Bazarr env-seeding of *arr API keys~~ | Confirmed unsupported (§2.5): one-time UI configuration, persisted on NFS config volume |
| Provider rate limits / auth failures | Start with one provider (OpenSubtitles), add others after stable |
| NFS write contention with Sonarr/Radarr imports | Bazarr writes are small; no observed issue in community deployments; monitor |
| Bazarr version drift vs *arr APIs | Pin image tag; upgrade deliberately via Renovate/PR like other apps |