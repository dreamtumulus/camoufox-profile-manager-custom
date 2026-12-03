# REST API reference

Unreleased [automation workflow endpoints](automation.md#api-and-playwright-integration)
provide declarative steps, versioned target review, durable run receipts and cancellation.

The API is the same one the web UI uses. A running instance serves interactive
documentation at **`/docs`** (Swagger) and **`/redoc`**, generated from the code —
that is the authoritative schema. This page is the guided tour, and the
[stability contract](#stability-contract) below is what we promise to keep.

Base URL: `http://127.0.0.1:8000` by default. Endpoints live under **`/api/v1`**.

The unversioned `/api/...` paths that predate 0.2.0 keep working as aliases — same
routes, same behaviour — but are left out of the OpenAPI schema so a generated
client sees each operation once. New code should use `/api/v1`.

## Authentication

Two independent mechanisms, either of which satisfies the guard on every
`/api/...` route. Which ones are active follows from what is configured — there
is no separate auth switch:

1. **Nothing configured** (no users, no `CPM_API_KEY`): the API is open. This is
   the default, and it is fine because the app binds to loopback.
2. **`CPM_API_KEY` set**: every request must carry the key — the
   machine-to-machine path, unchanged from before user accounts existed:

   ```bash
   curl -H "X-API-Key: $CPM_API_KEY" http://localhost:8000/api/v1/profiles
   ```

   The key is compared in constant time. The web UI can send it too — paste it
   into the Settings screen, which stores it in that browser only.
3. **Any user account exists** (`camoufox-pm user add <name>`): the API requires
   a login session — or the API key, so machine clients keep working the day a
   human account is created. The web UI shows a login screen; other clients call
   `POST /api/v1/auth/login` and carry the `cpm_session` cookie it sets. There
   is no registration endpoint: accounts are created from the CLI, which
   requires shell access to the host.

**Configure at least one of them before binding to anything other than
`127.0.0.1`.** Without either, anybody who can reach the port can read your
profiles, including proxy passwords.

### Login sessions

```http
POST /api/v1/auth/login       {"username": "...", "password": "..."}
POST /api/v1/auth/logout
GET  /api/v1/auth/session
```

These three are the only unauthenticated API routes — login has to work logged
out, and `GET /auth/session` is how the UI decides whether to show the login
screen. Login and `GET /auth/session` answer
`{user_auth_enabled, authenticated, username}`; login additionally sets the
session cookie. Logout returns the action envelope and clears the cookie.

- A successful login sets `cpm_session`: **HttpOnly** (invisible to page
  scripts), **SameSite=Lax**, `Path=/`, and **Secure** when the request came
  over HTTPS or `CPM_SECURE_COOKIES=1`. It expires after `CPM_SESSION_TTL_HOURS`
  (default 168, one week).
- The session is server-side: the database stores only a SHA-256 of the token,
  and logout deletes the row, so a logged-out token is dead even if replayed.
- A failed login is a `401` with the same body whether the username exists or
  the password is wrong, costs an argon2 verification either way, and is
  delayed half a second.
- Passwords are hashed with argon2id; no response or log ever carries a
  password or a hash.

## Conventions

- Request and response bodies are JSON, except file upload and download.
- Resource endpoints return the resource itself. Action and system endpoints
  that have no resource to return use the envelope
  `{"success": bool, "message": str, "data": ...}`.
- **A field you send is authoritative, including `null`, which clears it. A field
  you omit is left alone.** This matters most on `PUT /api/v1/profiles/{id}`:
  send `{"proxy_config": null}` to detach a proxy; omit the key to leave it.
- Statuses: `400` for a bad request, `401` for missing or wrong credentials
  (API key or login session), `404` for a missing resource, `405` for a method
  the path does not accept, `409` for a state conflict, `422` for values that
  fail validation, `500` otherwise. `409` covers several conflicts, so it always
  carries a code that says which: `stale_write` when someone else saved the
  profile first, `conflict` for a profile that is running or leased elsewhere.

### Errors

Every non-2xx response from an `/api` route has one shape (`/health` is the
exception — see [System](#system)):

```json
{
  "error": {
    "code": "not_found",
    "message": "Profile with ID x1 not found",
    "details": null
  },
  "detail": "Profile with ID x1 not found"
}
```

- `error.code` is a stable snake_case token: `bad_request`, `unauthorized`,
  `not_found`, `method_not_allowed`, `conflict`, `validation_error`,
  `internal_error`. Browser Stop/Stop all can return `500 browser_exit_unconfirmed`:
  the affected session and lease remain tracked until exit can be confirmed.
  Use the fixed recovery guidance and retry explicitly; do not automatically
  replay a stop or profile handoff. Stop all still attempts other authorized
  profiles, rechecking operator access and auditing individual outcomes.
- `error.message` is always a single human-readable string — including for
  validation failures, which used to arrive as a list.
- `error.details` carries the structured specifics when there are any; for
  validation failures it is pydantic's error list, each entry with `loc`,
  `msg` and `type`.
- `detail` mirrors `error.message` for clients written against FastAPI's
  default shape. It is deprecated and goes away in 1.0; read `error.message`.

## Stability contract

`1.0` freezes, for the whole `1.x` line:

- the `/api/v1` paths, methods and status codes documented here;
- the names and types of every documented request and response field —
  fields are only ever *added*, never renamed or removed;
- the error shape above and its `error.code` values;
- the pagination shape on `GET /api/v1/profiles`.

New endpoints, new optional parameters and new response fields are **not**
breaking changes and can appear in any release. Anything that would break the
above waits for a `/api/v2`, at which point `/api/v1` keeps working.

Deliberately **outside** the contract, at 1.0 and after:

- the contents of the `fingerprint` summary on a profile — its values come from
  Camoufox's fingerprint catalogue and change when Camoufox does;
- `camoufox_options` in the launch response — launch internals, exposed for
  debugging;
- the entries of `actions` in profile statistics;
- the preset fields beyond `id` and `os` — they describe whatever Camoufox's
  captured devices carry.

### Deprecated, removed in 1.0

Everything here works throughout `0.2.x` and is marked deprecated in the
OpenAPI schema:

| Deprecated                                        | Use instead                          |
| ------------------------------------------------- | ------------------------------------ |
| Flattened `browser_*` fields on profile update    | the same keys in `browser_settings`  |
| `browser_session_id` in the launch response       | `profile_id` (it addresses the browser); the id was a random value nothing accepted |
| Top-level `detail` in error responses             | `error.message`                      |

The unversioned `/api/...` aliases outlive 1.0 — scripts against them keep
working for the whole `1.x` line — and are removed in 2.0.

## Profiles

### List

```http
GET /api/v1/profiles?page=1&per_page=25&status=active&group=<id>&search=shop
```

Returns `{profiles, total, page, per_page, has_next, has_prev}`. `search` matches
the name. This is the only paginated collection: groups and browsers stay small,
so those lists are returned whole.

### Create

```http
POST /api/v1/profiles
```

```json
{
  "name": "shop-de-01",
  "group": "<group id>",
  "notes": "free text",
  "generate_fingerprint": true,
  "fingerprint_preset": "windows:42",
  "browser_settings": {
    "os": "windows",
    "timezone": "Europe/Berlin",
    "languages": ["de-DE", "de"],
    "hardware_concurrency": 8,
    "window_width": 1280,
    "window_height": 720,
    "webrtc_mode": "replace",
    "geolocation": {"lat": 52.52, "lon": 13.405}
  },
  "proxy_config": {
    "type": "socks5", "server": "host:1080",
    "username": "u", "password": "p"
  }
}
```

Only `name` is required. Everything under `browser_settings` that you leave out is
generated as a consistent fingerprint.

`fingerprint_preset` pins the profile to a real device from
`GET /api/v1/fingerprints/presets`; the preset then defines the hardware, so
values it owns are not also generated. This needs the browser installed and
returns `400` if it is not, rather than creating a profile with a different
machine than the one asked for.

Responds `201` with the profile, including a `fingerprint` summary once one is
pinned.

### Read, update, delete

```http
GET    /api/v1/profiles/{id}
PUT    /api/v1/profiles/{id}
DELETE /api/v1/profiles/{id}
```

`DELETE` now moves the profile to Trash, retains its browser directory and pauses
its schedules. It is hidden from normal list/get/launch calls. A running or leased
profile returns `409`. Use the explicit Trash endpoint below to erase it.

`PUT` takes the same shape as create. `browser_settings` is **merged** over what
is stored, so sending one field does not reset the rest of the fingerprint. The
older flattened form (`browser_os`, `browser_timezone`, …) still works and is
merged the same way, but is deprecated — it goes away in 1.0.

#### Not overwriting someone else's save

Every profile carries a `row_version`, bumped by each save. Send back the one you
read and a save that landed in between is refused with **`409`** and the code
`stale_write`, instead of silently reverting it:

```http
PUT /api/v1/profiles/{id}    {"notes": "...", "row_version": 7}
```

```json
{"error": {"code": "stale_write",
           "message": "Profile … was changed by someone else since it was read; reload it and apply the edit again"}}
```

Reload the profile, decide what to do with the difference, and retry against the
`row_version` that comes back. The refusal writes nothing, so nothing is
half-applied.

Omitting `row_version` keeps the previous behaviour and stays supported: the
server then guards only against two requests overlapping, which cannot know about
an edit made against a form loaded minutes ago. Sending it is what protects a
long-lived form.

Not every write bumps the version. A proxy check and a browser launch write only
the columns they own — `proxy_check`, and the pinned machine with `last_used` —
precisely so that a thirty-second proxy check or a launch does not make every open
edit form fail to save. The consequence is that those writes cannot be guarded
this way either; nothing else in the API writes a profile without a version.

### Other actions

```http
POST /api/v1/profiles/{id}/clone              {"new_name": "...", "regenerate_fingerprint": true}
POST /api/v1/profiles/{id}/reset-fingerprint     {"fingerprint_preset": "windows:42"}
GET  /api/v1/profiles/{id}/stats
```

A clone gets **its own machine**, not a copy of the source's. `regenerate_fingerprint`
defaults to true, which drops the pinned fingerprint so the copy's first launch
resolves a new one — two profiles sharing a pin would report the same GPU, screen,
core count and noise seeds forever, which is provably one computer. Pass
`{"regenerate_fingerprint": false}` to copy the machine as well, and know what you
are asking for.

`reset-fingerprint` without a preset draws a new fpgen identity **and drops the
pinned machine**, so the next launch assigns fresh hardware. Send
`{"fingerprint_preset": "windows:42"}` to pin that real device immediately;
`{"fingerprint_preset": null}` explicitly selects fpgen. Profile browser settings
retain `fingerprint_source` and `fingerprint_preset_id`, and a pinned
`fingerprint` summary repeats them as `source` and `preset_id`.

```http
POST /api/v1/profiles/{id}/refresh-browser
```

Moves the pinned machine onto the installed browser version, changing only the
browser: the hardware and the noise seeds are kept. Use it when a profile's pin
has fallen behind the browser on disk — `fingerprint.browser_outdated` in the
profile response says when. Returns `400` if the profile has no pin yet.

The response's `fingerprint` summary carries `browser_major`, `installed_major`
and `browser_outdated` so a client does not have to parse the user agent.

```http
POST /api/v1/profiles/{id}/reconcile-os     {"keep_machine": true}
```

Brings a profile's `os` setting and its pinned machine back into agreement. The
summary reports the disagreement as `pinned_os`, `settings_os` and `os_mismatch`.

- `keep_machine: true` sets `os` to what the pin reports and changes **no**
  fingerprint value.
- `keep_machine: false` pins a machine resolved for the `os` setting instead —
  new screen, GPU, cores, fonts and noise seeds, and `browser_settings.screen` is
  updated to match.

`400` when the profile has no pin, when the pin's OS cannot be read, or when the
two already agree — regenerating hardware is irreversible for an account, so a
stale client cannot trigger it by accident.

```http
POST /api/v1/profiles/clear-geography    {"profile_ids": ["a1b2c3d4", ...]}
```

Unsets `timezone` and `geolocation` on each profile named, so Camoufox derives
both — and the WebRTC address — from where that profile's proxy comes out, as a
profile created today does. Languages and `locale` are not touched. Returns
`cleared`, `unchanged` (already followed the proxy) and `not_found`, so a bulk
call reports itself; `422` for an empty list.

## Checking a proxy

### Reusable proxy library

The protected `/api/v1/proxies` resource stores named proxy configurations.
The legacy `/api/proxies` paths are aliases. See the
[user guide](proxy-library.md) for assignment and recovery semantics.

| Method and path | Request / result |
| --- | --- |
| `GET /proxies` | `data.proxies`: public entries |
| `POST /proxies` | `name`, `type`, `server`, optional `username`, `password`, `country`; returns entry (201) |
| `PATCH /proxies/{id}` | `row_version` plus changed fields; returns entry |
| `DELETE /proxies/{id}?row_version=N` | Deletes the entry; assigned profiles retain their copy |
| `POST /proxies/{id}/check` | Runs a check; returns entry with `last_check` |
| `POST /proxies/import` | `{ "text": "host:port\\n...", "group_name": "..." }` (`group_name` optional); returns `created` entries, `skipped` line/reason pairs and `also_in_other_groups`, the number of created entries another group also holds. Only a proxy the same group already has is skipped |
| `POST /proxies/{id}/assign` | `{ "proxy_row_version": N, "profiles": [{"id": "...", "row_version": N}] }`; returns `assigned` IDs and `skipped` ID/reason pairs |

All results use the standard `ApiResponse` envelope. Public entries include
`id`, `name`, `type`, `server`, `username`, `country`, `has_password`,
`row_version`, `last_check`, `created_at` and `updated_at`. Passwords never appear
in library responses. Omitting a password during PATCH preserves it; `null`
clears it. Password writes and credential-dependent operations fail safely when
the encryption key is unavailable. Stale edits return 409.

Import accepts up to 100 nonempty lines / 64,000 characters, validates the whole
batch before writes, and skips exact duplicates. An optional `group_name` (up to
64 characters, trimmed; blank means ungrouped) files every created entry under
that library group; skipped duplicates keep their current group. Assignment accepts up to 100
distinct profiles and reports per-profile conflicts instead of overwriting a
running or concurrently changed profile. It copies credentials into the profile
under its operation lease; it does not create a reference to the library entry.

### Profile and unsaved checks

```http
POST /api/v1/profiles/{id}/check-proxy
POST /api/v1/proxy/check      {"proxy_config": {...}, "browser_settings": {...}}
```

Both reach the internet through the proxy and return the same shape: `reachable`,
`error`, `latency_ms`, the `location` it comes out at (`ip`, `country`,
`timezone`, `latitude`, `longitude`) and a list of `findings`, each with a
`level` of `error`, `warning` or `info`, the `field` it concerns and a message.

A proxy that does not answer is reported with `reachable: false` and an `error`,
not raised as a 5xx. The second form takes an unsaved proxy, which is what the
profile form uses so a proxy can be checked before the profile exists; omit
`proxy_config` to check the direct connection.

Checking a **saved** profile also keeps the answer on it, so the profiles list can
show a proxy's last state without asking again. It comes back as `proxy_check` on
the profile — `checked_at`, `reachable`, `error`, `latency_ms`, `ip`, `country`,
`timezone` and the same `findings` — and as `checked_at` on the check response
itself. It is `null` until the profile is checked, and again whenever its proxy
changes, because an answer from the previous proxy says nothing about the new one.
Nothing writes it but a check that was asked for; there is no polling.

## Cookies, templates and extensions

All paths below use the same authentication guard as profiles and have `/api`
aliases. These operations use the action envelope unless downloading a file.
See [cookies](cookies.md), [templates](templates.md) and
[extensions](extensions.md) for formats, browser requirements and limits.

| Method and path (under `/api/v1`) | Purpose |
| --- | --- |
| `POST /profiles/{id}/cookies/preview` | Validate `{format, text}` and return counts and safe row diagnostics |
| `POST /profiles/{id}/cookies/import` | Import `{format, text, mode, row_version, confirm_replace}` into a closed profile |
| `GET /profiles/{id}/cookies/export?format=json&row_version=N` | Download JSON or Netscape cookies from a closed profile |
| `GET /templates` / `POST /templates` | List or create reusable settings and extension snapshots |
| `POST /templates/from-profile` | Save `{profile_id, profile_row_version, name}` as a template |
| `PATCH /templates/{id}` | Change template fields with `row_version` |
| `DELETE /templates/{id}?row_version=N` | Remove a template without changing created profiles |
| `POST /templates/{id}/profiles` | Create an independent profile from `{name, group?, row_version}` |
| `GET /extensions` / `POST /extensions` | List extensions or upload a multipart `file` containing a local XPI |
| `DELETE /extensions/{id}?row_version=N` | Remove a library entry while preserving assigned copies |
| `GET /profiles/{id}/extensions` | Inspect the profile's extension snapshots and permissions |
| `PUT /profiles/{id}/extensions` | Set `{extension_ids, row_version}` on a closed profile |

Cookie formats are `json` and `netscape`; modes are `merge` and `replace`.
Replacement requires `confirm_replace: true` and a successful recovery archive.
Cookie contents never belong in application logs. Exports are sensitive files.
Templates exclude proxy credentials, stored sessions and the pinned fingerprint.
Extension assignment stores relative snapshots within profile data, so browser
launch and archive transfer do not depend on the original library entry.

## Tags and saved views

Profile create/update accepts `tags`; `[]` clears them. Tags are normalized,
deduplicated labels (at most 20, each at most 32 characters). List filters include
`search`, `group`, `status`, `tag` and repeated `tags`. Multiple tags must all
match; filtering happens before pagination. `group=__ungrouped__` selects profiles
without a group, and search matches names, IDs or email addresses.

`POST /profiles/tags` accepts `{profiles: [{id, row_version}], add: [], remove: []}`.
It returns `data.updated` and `data.skipped`; a conflict in one profile does not
silently overwrite it or discard other successes. Tags are metadata and can be
edited while a browser runs.

## Email addresses

Profile responses include `email`, the account the profile signs in with, or
`null`, and `email_allowed`, which is false for profiles that existed before
email addresses were introduced. Create and update accept neither:
`POST /profiles/emails` writes an address only to a profile without one that has
`email_allowed` and whose proxy passed a check within the last 30 minutes, and
`DELETE /profiles/{id}/email?row_version=N` removes it. Both are
administrator-only. See [profile email addresses](profile-emails.md).

`GET /saved-filters` returns `data.filters`. Create with `POST /saved-filters`
using `{name, config}`. Config stores `search`, `status`, `group`, `tags`,
`sort_key` and `sort_direction`. `sort_key` is one of `created` (with `desc`,
the newest-first order the list starts in), `name`, `id`, `group`, `os`,
`status` or `last_used`; a config that leaves it out means `name`. Update with `PATCH /saved-filters/{id}` and
`row_version`; delete with `DELETE /saved-filters/{id}?row_version=N`.
These views are shared by authorized users of the instance, not private per-user
records. See [profile organization](profile-organization.md).

Profile archives contain profile data, including assigned extensions and tags.
They do not carry the application's template, extension-library or saved-view
tables; preserving those requires the application database and its encryption
key as part of an offline copy of the installation.

## Running browsers

```http
POST /api/v1/profiles/{id}/launch    {"headless": false, "window_size": "1280x720"}
POST /api/v1/profiles/{id}/close
GET  /api/v1/browsers/active
POST /api/v1/browsers/close-all
```

Launch responds with `status` (`launched`, or `already_running` if the profile's
browser is already up), a `message` and the `process_id`. Closing a browser that
is not running is a no-op reported as `status: "not_running"`, not an error.

The first launch of a profile resolves its fingerprint and stores it; every
launch after replays it. Closing the browser window yourself is detected and the
session is cleaned up, so `/api/v1/browsers/active` reflects reality without
polling the process table.

Launching a profile that another instance has open returns **`409`**. Each
launch takes a lease on the profile, and `/api/v1/browsers/active` only sees
this instance's browsers — the lease is what one instance knows about another's.
Retry once the holder closes the browser, or wait out `CPM_LEASE_TTL` if that
instance is gone. There is no force-unlock endpoint: releasing another
instance's lease needs `camoufox-pm unlock` on the host.

## Moving a profile

### Recovery and first-run setup

```http
GET    /api/v1/trash/profiles
POST   /api/v1/trash/profiles/{id}/restore
DELETE /api/v1/trash/profiles/{id}?confirm=true
GET    /api/v1/system/browser
POST   /api/v1/system/browser/install
GET    /api/v1/system/updates            ?channel=stable|preview
POST   /api/v1/system/updates/prepare    ?channel=stable|preview
GET    /api/v1/system/update-recovery
POST   /api/v1/system/update-recovery/cancel
```

These endpoints use the same authentication as the rest of the API and return
`{success, message, data}`. Trash has no automatic expiry. Restoring it reuses
the original profile but leaves schedules paused. Permanent deletion requires
`confirm=true` and only accepts already-trashed, closed profiles.

Profile backups have been removed. The `/system/backups` endpoints no longer
exist, nothing copies a profile on a schedule, before an update or before a
cookie replacement, and `CPM_BACKUP_INTERVAL_HOURS` and `CPM_BACKUP_RETENTION`
are ignored. The archives an earlier version left in the data folder's `backups`
directory are deleted when the application next starts. To keep a copy of a
profile, export it with `GET /api/v1/profiles/{id}/export` and bring it back
with `POST /api/v1/profiles/import`, which creates a **new** ID/directory.
Archives contain session cookies and decrypted proxy credentials: keep them
private.

Browser status is `{installed, version, state, progress, message, error}`, where
`state` is `idle`, `downloading`, `ready` or `error`, and progress is 0–100 or null.
GET does not download anything. POST starts an in-process background download
and repeated POSTs while downloading reuse it. Poll GET to observe completion.
This delegates versioned installation to Camoufox and verifies a provided asset
digest. Incomplete first-run resources are reported and can be retried.

Update check queries the project's official GitHub releases, returning
`{current_version, latest_version, available, release_url, assets, error}`.
The channel defaults to `stable`; `preview` must be selected explicitly and
accepts published stable/RC tags, never drafts or downgrade offers. Use the same
channel for preparation as the check.
Prepare returns `{release_url, message}` for a newer release. It copies no
profile data. It fails with `409` when there is no newer release, and `503` when
the release check failed. It does not replace the running application: close it
and install the chosen release with the operating system installer.

Recovery status returns sanitized transaction state, optional manager/browser
versions and timestamp, `maintenance_active`, `can_cancel`, and
`automatic_install_available` (currently false). Recovery controls retain normal
authentication but use read-only session validation during maintenance. Cancelling
returns 409 after replacement starts or when a helper journal requires recovery.
Ordinary API requests receive 503 with Retry-After during maintenance. After a
restart with an interrupted transaction, use the [offline recovery CLI](update-recovery.md);
the app refuses to open/migrate data before recovery. No HTTP route accepts
arbitrary package paths, trust roots or restore destinations.

### Manual profile transfer

```http
GET  /api/v1/profiles/{id}/export      → application/zip
POST /api/v1/profiles/import[?name=…]  multipart: file=<archive.zip>
```

The archive carries the profile, its pinned fingerprint and its browser data
(cookies, storage, history, saved logins). Import assigns a new id, so an archive
can be restored next to the profile it came from.

- Exporting a **running** profile returns `409` — its databases would be copied
  mid-write. A profile leased by another instance is refused the same way, for
  the same reason.
- The archive is **not encrypted** and holds live session cookies and the proxy
  password. Treat it like the account itself.

## Device presets

```http
GET /api/v1/fingerprints/presets?os=windows
```

The fingerprints Camoufox captured from real machines. This one is wrapped in
the action envelope: the catalogue arrives as `data.presets`, each entry
`{id, os, screen, hardware_concurrency, gpu, vendor, user_agent}`, alongside
`data.total`. Pass an `id` as `fingerprint_preset` when creating a profile.

The catalogue reads without the browser installed; pinning one does not.

## Schedules

```http
GET    /api/v1/schedules
POST   /api/v1/schedules
GET    /api/v1/schedules/{id}
PUT    /api/v1/schedules/{id}
DELETE /api/v1/schedules/{id}
POST   /api/v1/schedules/{id}/run
GET    /api/v1/schedules/{id}/runs
```

A schedule runs one of two actions against a profile: `launch` (open its
browser; `run_minutes` optionally closes it again that many minutes later) or
`refresh_browser` (move its pinned fingerprint onto the installed browser
version, hardware untouched). Regenerating the hardware fingerprint is
deliberately **not** schedulable — it would make the profile a new machine on a
timer, which is what the pin exists to prevent; see
[scheduling.md](scheduling.md).

```json
{
  "profile_id": "a1b2c3d4",
  "action": "launch",
  "kind": "daily",
  "at_time": "09:00",
  "days": [0, 1, 2, 3, 4],
  "run_minutes": 15
}
```

- `kind` is `"interval"` with `interval_minutes`, or `"daily"` with `at_time`
  (`HH:MM`, 24-hour, read on the **server's** clock) and optional `days`
  (weekdays the schedule fires, `0` = Monday … `6` = Sunday; omitted = every
  day). A body whose fields do not match its `kind` fails validation.
- Creating against an unknown profile returns `400`. Deleting a profile deletes
  its schedules.
- The response carries `profile_name`, the planned `next_run_at` and the
  `last_run`, so a client does not join these itself.

`PUT` updates a schedule; omitted fields are left alone, and changing the
timing (or re-enabling) recomputes `next_run_at` from now. `enabled: false`
pauses a schedule without losing it.

`POST .../run` executes the action immediately, records the outcome, and does
**not** move the planned next run; it works on a paused schedule too. The run
record is returned:

```json
{"schedule_id": "x9y8z7w6", "outcome": "ok", "message": "Browser launched", ...}
```

`GET .../runs` lists the newest runs, newest first; the last 20 are kept per
schedule. `outcome` is `ok`, `skipped` (the browser was already running),
`error` (the message says why), or `missed` — the run fell due while the app
was not running and was skipped, never replayed.

## Groups

```http
GET    /api/v1/groups
POST   /api/v1/groups            {"name": "Client A", "description": "..."}
GET    /api/v1/groups/{id}
PUT    /api/v1/groups/{id}
DELETE /api/v1/groups/{id}
```

Deleting a group keeps its profiles; they become ungrouped.

## Auto onboarding parameters

The parameters accounts are onboarded with. None of these routes opens a
browser or creates anything on the platform; the routes that do are under
[Authorizing a row](#authorizing-a-row). Administrators and operators may call
them; a viewer gets `403`.

```http
GET  /api/v1/auto-onboarding/connection      the saved onboarder token, masked
PUT  /api/v1/auto-onboarding/connection      {"token": "1dk_onb_…"}: save or replace it
GET  /api/v1/auto-onboarding/presets         what the token may use, and what is chosen
PUT  /api/v1/auto-onboarding/presets         save what is chosen
GET  /api/v1/auto-onboarding/scopes          groups that have profiles to onboard
POST /api/v1/auto-onboarding/preflight       check the saved choices
```

**The token** is an onboarder token of 1DayAPI. It is sent only to
`https://1dayapi.com`, kept on this installation (encrypted when
`CPM_SECRET_KEY` is set, and `encrypted: false` says when it is not), and never
returned: a response carries its `preview`, the first twelve characters and the
last four. `PUT` shows the token to the platform first and saves only one the
platform accepts. A value that does not start with `1dk_onb_` answers `422`
(`onboard_token_malformed`) without asking; one the platform refuses answers
`409` (`onboard_token_refused`); either way a token saved earlier stays in use.
Replacing a token with another clears the node, proxy and organization chosen
with the old one, and `replaced` says so. An authorization belongs to the token
that made it, so a token is not replaced while one of its authorizations is
open: `409` (`authorizations_open`), with the rows' addresses in the message.
A token the platform already refuses can be replaced; its open authorizations
are then noted as `lost`.

**`GET /presets`** asks the platform anew each time, so it is also the refresh.
`options` holds the token's nodes and organization profiles and the proxy pool
of one node: `?node_id=`, or else the chosen node, or else the first. A pool
proxy is described by its `exit_ip`, `group` and `slots` (accounts it can still
take), never by how to reach it. When the platform refuses the saved token,
`options` is `null` and `connection.refused` is `true`; when it cannot be
reached, `options` is `null` and `options_error` says why. The saved `preset`
and its `version` are returned either way.

**The preset** is saved as it is chosen, finished or not: `PUT /presets` only
holds each field to its shape (`422` otherwise) and does not ask the platform.

| Field | Meaning |
| --- | --- |
| `node_id` | The node the accounts go out through |
| `proxy_mode` | `row`: each profile through the pool proxy that has its own exit; `auto`: the platform picks; `pool`: one pool proxy for every row |
| `proxy_group` | With `auto`, pick only inside this proxy group |
| `proxy_id` | With `pool`, the pool proxy |
| `org_id`, `domain` | An organization profile of the token, and one of its email domains |
| `org_manual`, `org_uuid` | For a token without organization profiles: name the organization by UUID |
| `note` | At most 500 characters |
| `concurrency_limit`, `rpm_limit` | Whole numbers from 0 to 100000, or `null` for the platform default |
| `scope_group` | The local group whose profiles are to be onboarded |

Accounts onboarded with an onboarder token always join the platform's default
group, so there is no field for it.

**`GET /scopes`** lists the groups that have at least one profile with an email
address that is not onboarded yet, with `pending` and `onboarded` counts. With
`?group=<id>` it also returns that group's profiles that have an address, newest
first and not paginated. Profiles outside every group are not offered, and an
operator sees only granted profiles. A row carries `onboarded`, `can_launch`
(whether the caller may run its browser) and `authorization`, the last
authorization asked for its address, or `null`. A profile is onboarded once the
platform has reported its account done, and it is told by profile and address
together: given another address it is another account. Authorizations still
open are asked about on the platform when this is read, so one that finished
while no page was open is counted here.

**`POST /preflight`** reads the platform again and answers
`{ok, version, issues, rows, ready, blocked}`. `issues` names what is missing
from the saved choices or no longer on offer, each as a `code` and the `field`
it is about: `node_missing`, `node_unavailable`, `node_offline`,
`proxy_group_unavailable`, `proxy_missing`, `proxy_unavailable`, `org_missing`,
`org_unavailable`, `domain_missing`, `domain_unavailable`, `org_uuid_missing`,
`org_uuid_invalid`, `scope_missing`, `scope_unavailable`, `no_ready_rows`.
Every row carries a `status`: `ready`, or the first thing in its way:
`onboarded`, `domain_mismatch`, and with `proxy_mode: "row"` also
`exit_unknown` (its proxy was never checked), `exit_failed`, `exit_not_in_pool`
and `exit_ambiguous`; a ready row in that mode names the pool `proxy_id` it
matched. It answers `409` without a token (`onboard_token_missing`) or with one
the platform refuses (`onboard_token_refused`). It does not check how many
accounts the node or an exit can still take: the platform decides that when a
job is created.

## Authorizing a row

A row's account is authorized by hand. The platform makes an authorize link,
which is opened in a new tab of the window the row's running browser already
shows; the account's owner consents there, and pastes back the code the page
then shows. Nothing is filled in or pressed on that page, and no route here
starts or stops a browser: that is
the profile's own `launch` and `close`. Administrators and operators may call
these routes for a profile they may launch.

```http
POST /api/v1/auto-onboarding/rows/{profile_id}/job          make a link and open it in the row's browser
GET  /api/v1/auto-onboarding/rows/{profile_id}/job          ask the platform how the authorization stands
POST /api/v1/auto-onboarding/rows/{profile_id}/job/code     {"code": "…"}: hand the pasted code to the platform
POST /api/v1/auto-onboarding/rows/{profile_id}/job/cancel   cancel an open authorization
```

Each answers
`{profile_id, onboarded, authorization, authorize_url, opened, opened_in}`.
`authorization` is `null` or:

| Field | Meaning |
| --- | --- |
| `status` | `pending`: the link waits for its code; `working`: the platform has the code; `done`; `failed`; `lost`: it can no longer be asked about |
| `outcome` | Of a finished one: `onboarded`; `reused` (an account already on the platform was authorized again, none was added); `mismatch` (another account than the row's was onboarded); `failed` |
| `error_code` | The platform's code for a failure, such as `account_exists`, `domain_mismatch`, `invalid_grant`, `callback_expired`, `job_cancelled` |
| `account_email` | The account that was onboarded |
| `node`, `proxy` | What it was made with; `proxy` is where it comes out, or `auto` / `auto:<group>` when the platform picks |
| `expires_at` | When the platform lets it lapse: 30 minutes for a link, 3 minutes once it has the code |
| `cooldown_until` | Until when the platform rests a new account |

Only `done` with `onboarded` or `reused` makes the row onboarded. A link made,
a code accepted and `working` are not success.

**`POST …/job`** makes the job with the saved choices: the node, the proxy by
`proxy_mode`, the organization and domain (or UUID), the note and the limits,
and the row's address as the account's name. `authorize_url` is the link, and
`opened` says whether it was opened in the row's browser; when it is `false`
the authorization stands and the link is to be copied there by hand.
`opened_in` says where: `tab`, a new tab of a window the browser already had,
or `window`, a new window of the same browser. The browser's driver can only
open windows, so a tab is had by asking a page that is already there for an
empty one, which is then sent to the link; that page is neither read nor
changed. A window is the fallback when no page can be asked (none is open, or
only the browser's own settings pages are) or none brings a tab up within a
few seconds. A row that already has an open authorization gets that one back,
with `opened: null` and nothing opened again, so asking twice never makes two
jobs. It is refused
with `409` before the platform is asked for a job, the error code saying why:
`onboard_token_missing`, `onboard_token_refused`, `row_unavailable` (no
address, or in no group), `onboarded`, `browser_not_running`, any `issues` code
of the preflight, or a row `status` other than `ready`. A refusal by the
platform itself is `409` with its code behind `platform_`:
`platform_node_at_capacity`, `platform_node_offline`, `platform_proxy_full`,
`platform_proxy_unassignable`, `platform_proxy_not_found`,
`platform_proxy_pool_empty`, `platform_invalid_request` and the like.

**`GET …/job`** asks the platform anew while the authorization is open, and
returns the link while it waits for its code. This is what records the result.

**`POST …/job/code`** hands the pasted text on as it is and does not keep it.
The authorize page shows the code as `code#state`; the platform holds the state
against the job, so a code that is incomplete or belongs to another row is
refused: `422` (`callback_invalid`), and the authorization goes on waiting.
`409` (`authorization_not_waiting`) when the row has no link waiting.

**`POST …/job/cancel`** has the platform cancel the job and free what it
reserved. One that finished meanwhile stays finished and is reported as such.

No authorize link, code or state is stored, logged or audited; the audit log
records `create_onboard_authorization`, `submit_onboard_code` and
`cancel_onboard_authorization` with the profile id only.

## RPA platform connection

The address and key of the RPA platform that the RPA onboarding page works
with. These routes keep the two and ask the platform whether it accepts the
key; the systems it offers are read by the next section, the profiles to work
on and the records by the two after that, onboarding itself by the one after
them, and the last is the page's casual browser. Administrators and operators
may call these routes; a viewer gets `403`.

```http
GET  /api/v1/rpa-onboarding/connection           the saved address, and the key masked
PUT  /api/v1/rpa-onboarding/connection           {"url": "http://127.0.0.1:18000", "key": "…"}: save or replace them
POST /api/v1/rpa-onboarding/connection/refresh   ask the platform whether it still accepts the saved key
```

**The address** is the platform's origin alone: no path, query or credentials
in it (`422`, `rpa_url_invalid`). The key goes with every request and the
platform itself speaks plain HTTP, so an address that is not on this computer
(`127.0.0.1`, `localhost`, `::1`) must use HTTPS (`422`, `rpa_https_required`).
While nothing is saved, `GET` reports `saved: false` and the usual address,
`http://127.0.0.1:18000`.

**The key** is sent to the saved address only, in the `X-API-Key` header, kept
on this installation (encrypted when `CPM_SECRET_KEY` is set, and
`encrypted: false` says when it is not), and never returned: a response carries
its `preview`, the first twelve characters and the last four, and less of a
short key. Its form is the platform's to judge, since the platform's initial
key is whatever its administrator set; only an empty one (`422`,
`rpa_key_missing`) and one with spaces or line breaks in it (`422`,
`rpa_key_malformed`) are refused unasked.

**`PUT`** shows the key to the platform first and saves both only when the
platform accepts it. `key_name` is what the platform calls the key, `null`
when it does not say (a platform started without an initial key checks no key
and names none). `replaced` says whether something was saved before. What was
saved before stays in use when:

| Answer | Code | Meaning |
| --- | --- | --- |
| `409` | `rpa_key_refused` | The platform does not accept the key: wrong, or disabled. |
| `503` | `rpa_unavailable` | The platform could not be reached, or cannot check keys just now. |
| `502` | `rpa_response_invalid` | The address did not answer like the platform. A redirect counts: it is not followed, so the key is not sent on. |

**`POST /refresh`** asks again with the saved key. A key the platform no longer
accepts is the answer, not an error: `200` with `refused: true` and
`refused_at`, and the key stays saved, to be replaced. One it accepts again is
no longer refused. `503` and `502` mean as above and change nothing: a platform
that cannot be reached has not refused the key. `409`
(`rpa_connection_missing`) when nothing is saved. `GET` reports what was last
learned and does not ask the platform.

Saving and replacing are recorded in the audit log, without the address or the
key.

## RPA platform systems

The systems of the RPA platform that accounts can be onboarded to, and what
this installation keeps for each: whether it is ticked, and what is filled in
for it. Administrators and operators may call these; a viewer gets `403`.

```http
GET /api/v1/rpa-onboarding/systems                  the platform's systems, as it has them now
PUT /api/v1/rpa-onboarding/systems/{code}/picked    {"picked": true}: tick or untick one
PUT /api/v1/rpa-onboarding/systems/{code}/params    {"values": {"node": "worker-01"}}: what is filled in for one
```

**`GET`** asks the platform each time it is called and keeps nothing of the
answer; nothing here asks on its own. It only reads: which systems can be
onboarded to is opened and closed on the platform. `409`
(`rpa_connection_missing`) when no address and key are saved. A system is
listed when all of these hold on the platform:

- one of its versions has both flows, `get_auth_link` and `submit_auth_code`;
- it is in the platform's system management, enabled, with its plugin found;
- it keeps a standing session.

```json
{
  "connection": {"saved": true, "url": "http://127.0.0.1:18000", "refused": false},
  "systems": [
    {
      "code": "iwz",
      "name": "ClaudeGateway",
      "version": "v1",
      "open": true,
      "params": [],
      "params_supported": true,
      "picked": true,
      "values": {}
    }
  ],
  "problem": null
}
```

| Field | Meaning |
| --- | --- |
| `version` | The version that has the two flows. |
| `open` | The platform has the system open now: its session, for that version, is `ready`, `busy` or `recovering`. |
| `params` | What `get_auth_link` asks for, as fields a form can show: `key`, `label` and `hint` in the platform's own words, `type` (`text`, `number` or `select`), `required`, `options` for a `select`, and `placeholder` for the empty choice when the platform gives one. Each option is `{value, label, node?}`: a live value/label from the platform, with the node a group belongs to. The page renders node → IP group as dependent selects. A value kept for a parameter the platform no longer names is not sent. |
| `params_supported` | `false` when the flow asks for something a form cannot show yet (an object, a list, a yes-or-no, a secret); such a system is not to be onboarded to from here. |
| `picked`, `values` | What this installation keeps for the system. |

When the platform cannot be read, the answer is still `200`: `systems` is
empty and `problem` is `rpa_key_refused`, `rpa_unavailable` or
`rpa_response_invalid`, meaning as in the section above. A refused key is also
noted on `connection`, as `POST /connection/refresh` would note it, and a
platform that answers again for a key it had refused clears that note.

**The two `PUT`s** keep their value on this installation and do not ask the
platform, so a tick and what is filled in stay while the platform has the
system closed or away, and count again when it is back. `code` is a system's
code in lower case, a letter first, then letters, digits and `_`, at most 64
(`422` otherwise). `params` takes the place of what was saved for the system,
and saves it finished or not: whether a required parameter is still missing is
judged when an account is onboarded. At most 50 values; `422`
(`rpa_params_invalid`) for a name or a value that is too long. Nothing a
system's flow marks as secret is ever asked for here, so nothing kept by
`params` is a secret.

## RPA onboarding scope

Which profiles the RPA onboarding page works on: one group, shared by every
system, and its profiles that have an email address. This is the
installation's own; the platform is not asked, and no connection needs to be
saved. Administrators and operators may
call these; a viewer gets `403`.

```http
GET /api/v1/rpa-onboarding/scope    the groups, the chosen one, and its profiles
PUT /api/v1/rpa-onboarding/scope    {"group": "<group id>"}: choose the group
```

```json
{
  "groups": [{"id": "g1", "name": "UK", "size": 2}],
  "group": "g1",
  "rows": [
    {
      "profile_id": "p18",
      "name": "UK 18",
      "email": "user18@example.com",
      "exit_ip": "203.0.113.18",
      "onboarded": ["iwz"],
      "last_results": {"ccmax": "failed"}
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `groups` | Every group with a profile that has an email address, and how many it has (`size`). A group is offered whether or not anything is left to onboard in it: it may be finished on one system and not started on another. |
| `group` | The group whose profiles `rows` are: the saved one, or the first of `groups` when none is saved or the saved one can no longer be chosen. `null` when there is no group to choose. |
| `rows` | The group's profiles that have an address, newest first and not paginated. |
| `exit_ip` | Where the profile's own proxy came out when last checked; `null` when it was never checked or the check failed. |
| `onboarded` | The codes of the systems this profile's account is on. An account is told by profile and address together, without regard to case. |
| `last_results` | The newest record's result for each system that has one: `done`, `failed`, `unknown`. A chosen system that is not in `onboarded` and whose last result is `failed` or `unknown` is what the row's Retry button is for. |

A profile without an address, and one outside every group, is neither listed
nor counted. Only profiles the caller may see count, so an operator is offered
the groups of the profiles granted to them, with their own sizes.

**`PUT`** keeps the group on this installation, one for everyone who uses it,
and answers as `GET` does for the group just chosen. `404`
(`rpa_scope_unavailable`) for a group that is gone or has no profile with an
address the caller may see; what was chosen before then stays.

## RPA onboarding records

One record for each onboarding of one account to one system, and what came of
it, whatever the system and the scope. A record is written when the platform
has a result for a code that was handed over: the account created, not
created, or to be verified. A failure or an unknown result keeps the
platform's own words in `reason`, so they still read after the browser has
been closed. This is the route the records drawer of the RPA onboarding page
reads. Administrators and operators may call it; a viewer gets `403`.

```http
GET /api/v1/rpa-onboarding/records?limit=100             the newest records
GET /api/v1/rpa-onboarding/records?limit=100&before=156  those older than record 156
```

```json
{
  "records": [
    {
      "id": 255,
      "at": "2026-11-30T09:12:00Z",
      "profile_id": "p18",
      "profile_name": "UK 18",
      "email": "user18@example.com",
      "system": "iwz",
      "system_name": "ClaudeGateway",
      "order_no": "IWZ-ACC-20261130-000123",
      "result": "done",
      "reason": null
    }
  ],
  "total": 255,
  "left": 155
}
```

| Field | Meaning |
| --- | --- |
| `id` | Runs in the order the onboardings happened. Pass the last one read as `before` to read the page after it; a record added meanwhile does not move the pages. |
| `profile_name`, `system_name` | What the profile and the system were called when it happened, so a record still reads after the profile is renamed or deleted, or the system leaves the platform. |
| `order_no` | The platform's number for the order; `null` when it failed before one was given. |
| `result` | `done`, `failed`, or `unknown` for an onboarding whose outcome the platform could not say. |
| `reason` | The platform's own words when it failed or gave no clear result; `null` when the account was created. It holds no key, authorization link or authorization code. |
| `total` | Every record, whatever the page. |
| `left` | How many are older than the last of `records`. |

Records come newest first, at most `limit` of them (1 to 100, 100 unless
given). Only records of profiles the caller may see are returned or counted,
so an operator reads those of the profiles granted to them; a record of a
profile deleted since is the administrator's to read. A record holds no key,
authorization link or authorization code.

## RPA onboarding: a row

Onboarding an account takes three steps, all begun by the Onboard button of a
row. The first is a call; the other two the server does by itself while the
row's browser is open, as the person signs in and authorizes in it.

```http
POST /api/v1/rpa-onboarding/rows/{profile_id}/open    step one: open the row's browser on claude.ai, and have it watched
POST /api/v1/rpa-onboarding/rows/{profile_id}/retry   after a failed result: load claude.ai/new, then take new orders
GET  /api/v1/rpa-onboarding/progress                  steps two and three: how far the watched rows have come
```

### Step one: the row's browser on claude.ai

```json
{"profile_id": "p18", "browser": "launched", "url": "https://claude.ai", "systems": ["iwz"]}
```

It starts the profile's own browser exactly as launching the profile does:
its data, its proxy, its pinned machine, and a maximized window. Then it sends
it to `https://claude.ai`, whatever `CPM_START_URL` is. `browser` is
`launched` when this call started it and `already_running` when it was open
already. A browser that was open is used as it is: a tab it has on claude.ai
is brought to the front without being loaded again, and a tab is opened only
when it has none. With automation on in Settings, the profile's address is
entered on a sign-in page this call opened, as after a launch.

`systems` are the systems the browser is watched for from this call on, in
the order the platform lists them: those ticked here, open on the platform,
with everything they ask for filled in, and not ones the account is on
already. The platform's systems are read for this, and nothing more is asked
of it. `systems` is empty, and the browser is opened all the same, when
nothing qualifies, no connection is saved, or the platform cannot be read.
Calling again settles the systems anew.

The caller needs the right to launch the profile.

| Answer | Code | Meaning |
| --- | --- | --- |
| `409` | `rpa_row_unavailable` | The profile is in no group, has no email address, or is gone. |
| `409` | `rpa_sso_password_missing` | Automation is on, but no shared Authentik password is saved; no browser was opened. |
| `409` | `rpa_browser_locked` | Another instance has the profile open. |
| `500` | `rpa_browser_failed` | The browser did not start. An administrator is told why in the manager's words; anyone else only that it failed. |

With automation on and the shared password saved, a just-opened Claude login
page is filled with the profile's email and its SSO button is pressed; the
Authentik identity and password pages that follow are filled with the profile's
email and the shared password. Each page is waited for up to 60 seconds. A
missing or changed form, a wrong password, MFA or a consent page is left for
the person, and nothing is retried. With automation off, none of this is done.

Each call that opened or showed the browser is recorded in the audit log as
`open_rpa_row`.

### Retry after a failed result

```json
{"profile_id": "p18", "browser": "launched", "url": "https://claude.ai/new", "systems": ["iwz"]}
```

For a row whose newest record says a chosen system failed or gave no clear
result, this opens the row's own browser (or uses the one that is open) and
has the page **it navigates** go to `https://claude.ai/new`. It waits for that
page to load: the address is `/new`, `load` has completed, and the main input
is there, within 120 seconds. If the page goes to `/login`, the person is
given up to 10 minutes to sign in; the wait then continues on the same page.

**Only this retry's own page counts.** A page the person typed `/new` into,
another tab that happened to be there, a page that was already on `/new`
without this navigation, a page that does not reach `/new` in time, and a
sign-in that does not finish are not accepted. Nothing is asked of the
platform before the page has loaded; a rejected page takes **no order and no
link**.

Once the page is accepted, a new order and the authorize link are taken for
the systems whose last record was `failed` or `unknown` and which are still
chosen, open and not onboarded. They are handed over as in step two, and the
link is opened in a new tab; a successful result closes the browser as usual.
The row's `last_results` says which systems are eligible; the answer's
`systems` are the ones this call started.

| Answer | Code | Meaning |
| --- | --- | --- |
| `409` | `rpa_retry_not_available` | No chosen system of the row has a `failed` or `unknown` last record. |
| `409` | `rpa_retry_busy` | A round or another retry is under way for the row. |
| `409` | `rpa_row_unavailable` | The profile is in no group, has no email address, or is gone. |
| `409` | `rpa_browser_locked` | Another instance has the profile open. |
| `500` | `rpa_browser_failed` | The browser did not start. |

The call is recorded in the audit log as `retry_rpa_row`. The page work is a
task: this answer comes at once, and `GET /rpa-onboarding/progress` says how
it goes. A page that is not accepted ends as `failed` with
`rpa_page_not_ready`, `rpa_login_timeout` or `rpa_sign_in_failed`; the row keeps its
Retry button.

### Step two: from sign-in to onboarding, the authorize link

Nothing calls for this step: the server does it by itself while the browser
of step one is open. It reads the address of every tab of that browser, and
nothing else of any page.

When **one tab that was on `https://claude.ai/login` comes to
`https://claude.ai/onboarding`**, the systems of `systems` are gone through,
one after the other, at once and without waiting for the page to load:

1. an order number is asked of the platform (`POST /api/orders`, with the body
   the flow's own guide gives);
2. the system's authorize link is asked for with that number (`get_auth_link`),
   again every 5 seconds while the platform says another order is ahead, for
   10 minutes at most;
3. the link is opened in a new tab of the same browser. The tab that came to
   onboarding is left where it is.

A system that fails says why, and the next one is gone on with.

What counts as that passage: both addresses with anything below or after them
(`/login/…`, `/onboarding?…`), on `claude.ai` or `www.claude.ai`, over HTTPS,
in the same tab; other addresses in between, such as a sign-in provider's, do
not break it. A tab that reaches onboarding without having been on the
sign-in page does not count, nor does one that goes from the sign-in page
anywhere else. Every later passage starts another round, with new order
numbers, as long as the browser is open; one that happens while a round is
under way does not start a second. The watching has no time limit and ends
with the browser. It is kept in memory, so nothing is watched after the
application restarts.

One thing starts a round without a passage: calling step one again for a row
that has a system which failed, while a tab of its browser is on the
onboarding page. Only the systems that failed are gone through then.

### Step three: Copy code, and the code handed to the platform

The tab a link was opened in is watched on, and only that tab: a link opened
by hand in another is not. When it **has been on
`https://claude.ai/oauth/authorize` and comes to
`https://platform.claude.com/oauth/code/callback`**, the page there shows the
authorization code and a button that reads "Copy code". A press of that
button is waited for. Authorizing and pressing are the person's: nothing is
pressed or filled in for them.

When the button is pressed:

1. the code is read from what the page shows: the one `code#state` whose
   state is that of this tab's link. A page that shows no such code, or more
   than one, hands nothing over (`rpa_code_not_found`);
2. it is handed to the platform with the order's number (`submit_auth_code`,
   synchronous and without an idempotency key, so that the platform keeps no
   task with the code in it);
3. what follows depends on whether the platform has a result.

| The platform says | What is done |
| --- | --- |
| `succeeded` | The account is recorded as onboarded to that system, a record is written (`done`), and the whole browser is closed. |
| `failed`, with the system's reason | A record is written (`failed`, with `reason`), the whole browser is closed, and the row says the reason. It is not onboarded. |
| `unknown` | A record is written (`unknown`, with `reason`), the whole browser is closed, and the row says the result is to be verified. It is not onboarded, and nothing keeps it from being gone through again: whoever does so should look in the system first, since the account may exist. |
| a refusal, or no answer | Nothing is recorded and the tab stays open: the row says why, and the button can be pressed again. |

After an error of the platform's own in the middle of the flow (a `5xx`), or
when it could not be reached, the order is read once (`GET /api/orders/{no}`):
one the platform had already handed to the system is treated as `unknown`,
since the account may exist.

The code is handed over once: presses while it is being handed over, or after
there is a result, do nothing. Once every system of that press has a result,
the whole browser is closed with the code's tab and the onboarding tab, and
the profile is released. A system that failed before a code was handed over
keeps the browser open, so that another press of Onboard needs no new
sign-in. A later link for the same system takes the earlier one's place,
whose tab is then no longer watched: its code would be refused.

The platform gives a link three minutes to be answered with its code, counted
from when the link was handed out.

### Progress

```json
{
  "rows": {
    "p18": {
      "iwz": {"state": "onboarded", "reason": null, "message": null, "order_no": "IWZ-ACC-20261130-000123"}
    }
  }
}
```

| `state` | Meaning |
| --- | --- |
| `waiting` | The browser has not gone from the sign-in page to onboarding yet. |
| `waiting_page` | A retry is waiting for its own `claude.ai/new` to load. |
| `waiting_login` | A retry was sent to `/login`; the person is signing in, for up to 10 minutes. |
| `applying` | An order number is being asked for. |
| `fetching` | The authorize link is being asked for. |
| `queued` | Another order is ahead on the platform; it is asked again every 5 seconds. |
| `opened` | The link is open in a tab of the browser, to be authorized. |
| `awaiting_copy` | That tab shows the code; a press of its Copy code button is waited for. |
| `submitting` | The code is being handed to the platform. |
| `onboarded` | The account was created. |
| `unknown` | The system gave no clear result; `message` is what the platform said. To be verified in the system. |
| `failed` | It did not get further; `reason` says why. |

| `reason` | Meaning |
| --- | --- |
| `rpa_platform_refused` | The platform answered and would not. `message` is its own code and words, such as `SESSION_NOT_READY: …` for a system it has closed since, or `BUSINESS_REJECTED: …` for a code that is not the current link's. |
| `rpa_create_failed` | The system did not create the account. `message` is the reason it gave. |
| `rpa_code_not_found` | Copy code was pressed, and the page shows no code of this link. |
| `rpa_queue_timeout` | Still queued after 10 minutes. |
| `rpa_key_refused` | The platform no longer accepts the key; also noted on the connection. |
| `rpa_unavailable`, `rpa_response_invalid` | The platform could not be reached, or did not answer like itself. |
| `rpa_connection_missing` | The connection was removed meanwhile. |
| `rpa_order_settled` | The platform says the order already has its final result. |
| `rpa_page_not_ready` | A retry's page did not reach `claude.ai/new` and load in time; no order was taken. |
| `rpa_login_timeout` | A retry went to `/login` and the person did not finish signing in within 10 minutes; no order was taken. |
| `rpa_sign_in_failed` | The automatic sign-in (address, SSO, Authentik) did not get through, also after the page was opened once more; no order was taken. Written for a queued row as well, which then ends at once instead of waiting out its 10 minutes. |
| `rpa_link_invalid` | What the platform handed out is not an HTTPS address; it is not opened. |
| `rpa_browser_gone` | The browser was closed before the link could be opened. |

`GET /progress` reports the rows whose browser is watched and is still open,
for profiles the caller may see. A row whose browser was closed is not
reported; whether it is onboarded is in the scope, and what came of it in the
records.

The order number is kept, in `rpa_onboarding_order`, with how far it came.
**Neither the authorize link nor the code is kept.** Both are credentials:
each goes from where it came to where it is used, and is in no table, no log
and no answer of this API. The link's `state`, by which its code is told, is
held in memory while the tab is watched. The audit log has `open_rpa_auth_link`
for a link that was opened and `submit_rpa_auth_code` for a code that came to
a result, with `failure` when the account was not created, both for whoever
pressed Onboard on the row.

## RPA onboarding: automation

The first block of the RPA onboarding page: what the program does inside an
account's browser on its own. These are the same three settings as
`/api/v1/system/automation`, `/system/human-level` and
`/system/rpa-authentik-password`, kept in the same place; these routes open
them to operators, who cannot call the Settings ones. Administrators and
operators may call these; a viewer gets `403`.

```http
GET /api/v1/rpa-onboarding/automation                     the three settings, without the password
PUT /api/v1/rpa-onboarding/automation                     {"enabled": true}: the master switch
PUT /api/v1/rpa-onboarding/automation/human-level         {"level": "off" | "basic" | "realistic"}
PUT /api/v1/rpa-onboarding/automation/authentik-password  {"password": "…"}: save or replace it
```

Every one of them answers with all three as they are afterwards:

```json
{"enabled": true, "locked": false, "human_level": "realistic", "password_saved": true}
```

`locked` says that `CPM_AUTOMATION_ENABLED` decides the switch; changing it is
then refused with `409` `rpa_automation_locked`. The password is stored as
typed and no route returns it: `password_saved` only says that there is one.
A body that is not exactly the one field is `422`. Each change is audited
under the same names as the Settings routes use: `enable_automation` or
`disable_automation`, `set_human_level`, `set_rpa_authentik_password`.

With the switch off, `POST /rpa-onboarding/auto` is refused and a running
queue pauses between rows; a row's own `open` still works and leaves the
browser alone. With the switch on and no password saved, a row's `open` is
refused with `409` `rpa_sso_password_missing` before any browser is opened,
and so are `POST /rpa-onboarding/auto` and `POST /rpa-onboarding/auto/resume`:
the queue signs every row in with that password, so it neither starts nor goes
on without one. With the switch off, both name the switch
(`rpa_automation_off`), not the password.

## RPA onboarding: the casual browser

The Firefox button of the RPA onboarding page opens the bundled browser for
casual use and closes it again. It is no profile's browser and has nothing to
do with the RPA platform: no connection needs to be saved. Administrators and
operators may call these; a viewer gets `403`.

```http
GET  /api/v1/rpa-onboarding/firefox         {"state": "closed"}: whether it is open
POST /api/v1/rpa-onboarding/firefox/open    open it; answers once it is
POST /api/v1/rpa-onboarding/firefox/close   close it and remove its data
```

`state` is `closed`, `opening`, `open` or `closing`; the two in the middle are
what a `GET` sees while another request is at it. There is one such browser
for the whole installation, on the computer the server runs on: whoever may
use the page sees it open and may close it, and opening one that is open
answers `open` and starts nothing.

What is opened:

- **This computer as it is.** Nothing about the device is made up: the screen
  a page sees is this computer's own, at its own scaling, and so are the
  system and the graphics. This is unlike a profile's browser, which shows a
  generated device.
- **A maximized window.** It is maximized from the moment it appears, and
  Restore lands on a window in the middle of the screen: its new data folder
  says that is how the window was left, which the browser reads before it
  draws one. No extension is loaded for this.
- **The system's proxy settings.** It reaches the network as any browser on
  this computer does: it follows the operating system's proxy settings, and
  uses no proxy of its own, none from the library and no profile's. A site
  sees whatever address this computer shows, which is its own address where
  the system has no proxy set.
- **Nothing kept.** It starts on an empty page with a new data folder under
  `rpa-firefox/` beside the database, removed when it closes. What an unclean
  exit left there is removed when the application next starts.

Its window and this computer's graphics card are arranged as for a profile's
browser; see "What follows the computer instead" in
[profile-settings.md](profile-settings.md).

It is `closed` again, and its data removed, when `POST /close` is called, when
its window is closed by hand (also where closing the last window leaves the
application running, as on macOS), and when the application stops.

| Answer | Code | Meaning |
| --- | --- | --- |
| `409` | `rpa_firefox_not_installed` | The bundled browser is not installed yet; install it in Settings. |
| `503` | `rpa_firefox_failed` | It did not start, for instance where the server has no desktop. Why is in the server log. |
| `503` | `rpa_firefox_not_closed` | Its exit could not be confirmed; it is still reported `open`. |

Every opening and every closing is recorded in the audit log. One made through
these routes is recorded as whoever called them. A closing no request asked
for is recorded as the system's, as `close_rpa_firefox` about `window_closed`
when its window was closed by hand or the browser was quit, and about
`application_stopped` when the application stopped with it open. An
application that is killed outright records nothing; the browser's data is
removed when it next starts.

## Bulk editing

```http
GET  /api/v1/profiles/export/excel     → .xlsx
POST /api/v1/profiles/import/excel     multipart: file=<sheet.xlsx>
```

Import always creates new profiles rather than updating existing ones. The export
contains proxy passwords in clear text. See [excel.md](excel.md).

## System

```http
GET  /health                                liveness and database state
GET  /api/v1/system/status                  counts, load, memory, disk, uptime
GET  /api/v1/system/info                    name, version, uptime
GET  /api/v1/system/config                  effective configuration, no secret values
PUT  /api/v1/system/automation              { "enabled": true|false }: the automation master switch
PUT  /api/v1/system/rpa-authentik-password  { "password": "..." }: shared Authentik password; never returned
GET  /api/v1/system/profiles/diagnostic     profiles whose storage looks wrong
POST /api/v1/system/profiles/cleanup        remove orphaned profile directories
POST /api/v1/system/restart                 close all browsers, ready for a restart
```

`/health` is deliberately unversioned, so probes survive API versions. An
unhealthy instance answers with the same body under a `503`, so a load balancer
or container healthcheck sees the failure without parsing anything.

`/api/v1/system/config` reports whether encryption, the API key and user login
are on, the bind address, the database path and whether the browser is
installed — it never returns the values of secrets. It backs the Settings
screen, which no longer shows the three automation settings: they are the
first block of the RPA onboarding page, read and saved through
`/api/v1/rpa-onboarding/automation`. `automation_enabled` is the master switch for what the program does
inside a profile's browser on its own, and `automation_locked` says that
`CPM_AUTOMATION_ENABLED` decides it. `rpa_authentik_password_saved` says
whether the shared Authentik password is saved; the password itself is never
returned.

`PUT /api/v1/system/automation` saves that switch (administrators only) and
answers `{ "enabled": ..., "locked": false }`; it applies to browsers opened
from then on. While `CPM_AUTOMATION_ENABLED` is set it answers `409`.

`PUT /api/v1/system/rpa-authentik-password` saves the shared password
(administrators only) and answers `{ "saved": true }`. It is stored as typed in
this installation's settings, not encrypted, and no route returns it. It is
used **only while `automation_enabled` is on**, when a browser opened for RPA
onboarding is on Claude's login page: the app presses Claude's SSO button and
then fills Authentik's identity field with the profile's email and its password
field with this password. Turning automation off stops both fills.

`/api/v1/system/restart` does **not** restart the process; it closes every
browser so you can restart it cleanly yourself.

## Example: create a profile and run it

```bash
API=http://localhost:8000

ID=$(curl -s -X POST $API/api/v1/profiles \
      -H 'Content-Type: application/json' \
      -d '{"name":"demo","browser_settings":{"os":"windows"}}' \
      | python3 -c 'import sys,json; print(json.load(sys.stdin)["id"])')

curl -s -X POST $API/api/v1/profiles/$ID/launch \
     -H 'Content-Type: application/json' -d '{"headless":false}'

curl -s $API/api/v1/browsers/active
curl -s -X POST $API/api/v1/profiles/$ID/close
```
