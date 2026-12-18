# Subtearium Implementation Plan

Automatic lyrics fetching/backfill for the music library: scans the NFS music
share, matches tracks, and writes `.lrc` sidecar files next to them so players
(Navidrome, Plex, anything else reading the share) show synced lyrics.
Deployed via Flux into the `media` namespace following existing repo conventions.

Status: **implemented** (manifests written 2026-12-17; one-time UI runbook in §3.4 remains)

---

## 1. Goal & Requirements

- Deploy **Subtearium** (`hvlife/subtearium`) to auto-fetch/backfill synced
  lyrics (`.lrc`) for the music library managed by Lidarr/Navidrome.
- The library is the same NFS share Lidarr writes to; `.lrc` sidecars must be
  written **next to the tracks** and be readable by everything else on the NAS
  (Plex runs outside the cluster but reads the same share).
- Follow existing repo patterns (bjw-s `app-template` chart via OCIRepository,
  per-app `ks.yaml`, Authentik forward-auth, Homepage annotations).

---

## 2. Research Findings

### 2.1 What Subtearium is

- **Subtearium** (github.com/hv-life/subtearium, by the same author as
  hv-life repos) is a self-hosted music lyrics manager: it scans a music
  directory, identifies tracks, queries lyrics sources (LRCLIB and friends),
  and writes `.lrc` sidecar files alongside the audio files.
- Single Go binary on a plain **alpine** base (~14 MB multi-arch image,
  `amd64`/`arm64`), listens on **2137** (`LEPTOS_SITE_ADDR=0.0.0.0:2137`
  baked into the image). State lives in a SQLite DB under `/app/data`.
- The project is **pre-1.0 beta** (README warns about breaking changes);
  releases are infrequent (0.3.2 → 0.4.0 in Dec 2026, both tags pushed
  2026-12-05, `latest` points at the same build).

### 2.2 Runtime identity — no PUID/PGID support

The upstream Dockerfile has **no `USER` directive** (runs as root) and the
compose file passes **no PUID/PGID env** — the image does not support the
linuxserver-style identity-drop env vars at all. Root would get squashed on
the NFS media share, so the identity drop happens at the **pod
securityContext** instead, mirroring bazarr/sabnzbd:

- `runAsUser: 1026`, `runAsGroup: 65537`, `fsGroup: 65537`
- `fsGroupChangePolicy: "OnRootMismatch"` (large share; avoid recursive chown)
- `supplementalGroups: [100]` (keeps lidarr/navidrome-owned files readable)

Files written by UID 1026 with the default umask are world-readable, which is
the best available guarantee for Plex reading the `.lrc` files (Plex is not in
the cluster, so no pod-level securityContext can cover it directly).

### 2.3 Secrets — none needed

All Subtearium configuration (library path, lyrics sources, scan intervals) is
done **once in the UI** and persisted on the config volume — same
configuration-free pattern as bazarr's *arr connection and mousesearch. No
ExternalSecret, no Infisical entries, no `envFrom`. The only env var is `TZ`.

### 2.4 Storage

| Purpose | Volume | Container path | Mode |
|---|---|---|---|
| Config (SQLite DB, locks, sync queue) | PVC `subtearium-config-v1` (longhorn, RWX) | `/app/data` | rw |
| Music library | NFS `192.168.10.3:/volume2/share/music` | `/music` | **rw** |

- Config PVC follows the tautulli/sabnzbd standalone-PVC + `existingClaim`
  pattern (`<app>-config-v1`, longhorn storageClass, 1Gi).
- Music mount path matches lidarr/navidrome exactly (`/music`) and is
  **read-write on purpose** — writing `.lrc` sidecars onto the share is the
  whole point of the app.

### 2.5 Auth — forward-auth, internal-only

Subtearium has no built-in authentication. It gets the standard
`<app>-auth` HTTPRoute on the **internal gateway only**, fronted by the
Authentik embedded outpost (`subtearium-auth` route + `provider-subtearium` /
`app-subtearium` blueprint entries). It stays LAN-only because the route is
attached to the internal gateway only: the app writes to the music share.
The provider still sets `external_host: https://subtearium.kalde.in`, like
every other proxy provider. Authentik uses it to match the hostname and to
redirect back after login; it does not expose anything externally. (The
first version left it out, and login never returned to the app.)

### 2.6 Icon

No `subtearium` entry exists in walkxcode/dashboard-icons or SimpleIcons
(404 on raw.githubusercontent), so the route carries **no
`gethomepage.dev/icon`** — Homepage falls back to its default. Add a custom
icon annotation once one exists.

---

## 3. Implementation

### 3.1 New files (as implemented)

```
kubernetes/apps/media/subtearium/
├── ks.yaml                     # Flux Kustomization (cluster-apps-subtearium)
└── app/
    ├── kustomization.yaml      # namespace: media, 4 resources
    ├── config-pvc.yaml         # subtearium-config-v1 (longhorn, RWX, 1Gi)
    ├── helmrelease.yaml        # app-template 5.3.0 deployment
    ├── httproute.yaml          # subtearium-auth (internal gateway only)
    └── ocirepository.yaml      # oci://ghcr.io/bjw-s-labs/helm/app-template:5.3.0
```

### 3.2 Files to modify (as implemented)

- `kubernetes/apps/media/kustomization.yaml` — added `./subtearium/ks.yaml`.
- `kubernetes/apps/security/authentik/app/blueprints/forward-auth.yaml` —
  added `provider-subtearium` + `app-subtearium` (`external_host` set to
  `https://subtearium.kalde.in`) and the matching `!KeyOf provider-subtearium` outpost line.

### 3.3 HelmRelease highlights

- Image `hvlife/subtearium:0.4.0` (Docker Hub, no registry prefix — chart
  prepends `docker.io/`). Pinned rather than `latest`: Renovate's flux manager
  tracks the image and opens update PRs, and the repo's existing rule holding
  0.x minor bumps for manual review fits the pre-1.0 beta.
- `strategy: Recreate` — SQLite DB under `/app/data`; never run two pods.
- Pod securityContext per §2.2; port 2137 Service; `dependsOn: longhorn`.
- Resources: 10m CPU / 128Mi request, 512Mi limit.

### 3.4 Post-deploy UI configuration (one-time runbook)

1. Wait for the `subtearium` HelmRelease to be Healthy and the outpost to
   pick up the new provider (~2 min after blueprint applies).
2. Open `https://subtearium.kalde.in` from inside the LAN/VPN (internal-only).
3. In the Subtearium UI:
   - Set the music library path to **`/music`**.
   - Enable **LRCLIB** as the lyrics source (and any others wanted).
   - Set scan/sync intervals to taste (daily scan + on-add is reasonable).
4. Trigger the initial backfill scan; watch progress in the UI.
5. Spot-check a few tracks: `.lrc` file appears next to the audio file on the
   share and Navidrome/Plex pick it up.

### 3.5 Verification checklist

- [ ] `kubectl -n media get pods -l app.kubernetes.io/name=subtearium` → Running, 1/1.
- [ ] No permission errors in pod logs writing to `/music`.
- [ ] `.lrc` files land next to tracks on the share (check from the NAS too).
- [ ] Files are readable by Plex (owner 1026, world-readable).
- [ ] Route responds behind authentik login; unauthenticated request redirects to outpost.
- [ ] Homepage auto-discovers the app under the Media group.

---

## 4. Decisions (confirmed 2026-12-17)

| Decision | Choice | Why |
|---|---|---|
| Image tag | pinned `0.4.0` | Renovate flux manager opens update PRs; no floating `latest` |
| Exposure | internal gateway only | writes to music share; route on internal gateway only |
| Identity drop | pod securityContext 1026:65537 | image has no PUID/PGID support; root gets squashed on NFS |
| Config storage | standalone longhorn PVC + existingClaim | tautulli/sabnzbd pattern; avoids NFS for SQLite |
| Music mount | NFS rw at `/music` | sidecars must be written next to tracks, same path as lidarr |
| Secrets | none | UI-configured, persisted on config volume |

## 5. Risks & Mitigations

- **Beta software / breaking changes**: pinned to `0.4.0`; Renovate PRs are
  the upgrade path, and the repo rule holding 0.x minor bumps for manual
  review gates any risky upstream change. Mitigations regardless: Recreate
  strategy, config PVC survives image updates, `maxHistory: 2` on the
  HelmRelease.
- **Duplicate/conflicting lyrics files**: Subtearium manages `.lrc` itself;
  don't run other lyrics tools against the same share concurrently.
- **Large initial scan**: first backfill hammers LRCLIB and the NFS share.
  Mitigation: run it off-peak; 512Mi limit is ample for a Go binary.
- **Missing icons**: cosmetic only (Homepage default icon) until a
  dashboard-icons entry exists.