# `/api/learn` — the classroom behind ohack.dev/learn

Students open `ohack.dev/learn`, type a first name and the class passcode, and write Python
that runs **in their own browser** (Pyodide). This blueprint does the four things the
browser can't: check the passcode, call the AI for the lesson's last level, show the
teacher who is on which level, and turn the whole thing off.

No student code ever runs on this server. The browser never talks to the AI gateway.

## Routes

| Route | Who | What |
|---|---|---|
| `GET /api/learn/status` | anyone | `{disabled}`. Never blocked by the switch. |
| `POST /api/learn/unlock` `{first_name, passcode}` | anyone | Checks the passcode against every class in `LEARN_EVENTS`. Right → a 4-hour class token + the lesson. Wrong → one generic 401. |
| `POST /api/learn/progress` | class token | Level, state, last error (type + line only), runs, raised hand. |
| `POST /api/learn/ai/generate` `{prompt}` | class token | The lesson's fixed system prompt + the student's prompt → `{story}`. |
| `GET /api/learn/admin/roster?event=` | `volunteer.admin` | The class list for the teacher view. |
| `POST /api/learn/admin/roster/clear` `{event}` | `volunteer.admin` | Delete that class's list. |
| `GET /api/learn/admin/config` | `volunteer.admin` | Switch state, classes, AI key status, models (names and yes/no — never a hash, secret or key). |
| `POST /api/learn/admin/kill-switch` `{disabled}` | `volunteer.admin` | Turn the classroom off / on. |
| `POST /api/learn/admin/classes` `{name, lesson, passcode}` (+ `slug` to edit) | `volunteer.admin` | Add or change a class. The passcode is hashed here. |
| `POST /api/learn/admin/classes/delete` `{slug}` | `volunteer.admin` | Remove a class, its list, and sign its students out. |
| `POST /api/learn/admin/sessions/end` | `volunteer.admin` | Sign every student out. |
| `POST /api/learn/admin/gateway-key` `{budget?}` | `volunteer.admin` | Create the AI key (default $5 limit, 30 days). Replaces the current one. |
| `GET /api/learn/admin/gateway-key/usage` | `volunteer.admin` | Dollars spent against the limit. |
| `POST /api/learn/admin/models` `{models}` | `volunteer.admin` | Which models write stories, in order. |
| `POST /api/learn/admin/ai-test` | `volunteer.admin` | One real story per model, timed. |

The class token goes in `Authorization: Bearer …` (the only header CORS allows for this).
Errors are always `{error: <code>, message: <friendly sentence>}` — never a stack trace,
key, URL or provider text. `busy` and `rate_limited` also carry `retry_after` in the BODY:
a cross-origin page cannot read the `Retry-After` header.

## Setting up a class — all on `/admin/learn`, no Fly secrets

1. **Add a class**: name, lesson, passcode. The server hashes the passcode and keeps only
   the hash. Passcodes are compared after trimming, collapsing spaces and lower-casing, so
   "Blue  Otter 42" on the board works as "blue otter 42". 6–64 characters; two classes
   can't share one (nobody could tell which class a student meant).
2. **Create AI key**: the server asks the gateway for a key with a spending limit (default
   $5, 30 days) and stores it Fernet-encrypted. **The limit is the hard cost stop** — the
   rate limits below are per process.
3. **Test the AI**: one real story per model with timings. Reorder the models if needed.

Everything is in one Firestore doc, `learn_config/global`: `disabled`, `classes`
(`{slug: {name, lesson, hash}}`), `token_secret` (signs class tokens; made by the server
the first time a class is saved — nobody sets or sees it), `gateway` (`key_enc`, alias,
limit, dates) and `models`. Each worker reads it through a 5-second cache, so a change
takes up to ~5 s to reach every worker and machine. If Firestore can't be read, the last
copy read is used.

- **Change a passcode**: edit the class and type a new one. New joins need it at once;
  students already in keep going until their token expires (4 h). "Sign everyone out" or
  deleting the class ends sessions now.
- **Replace the AI key**: "Create AI key" again (the old one is deleted at the gateway).

Creating an AI key needs `LITELLM_MASTER_KEY` and `GATEWAY_KEY_ENCRYPTION_KEY` on the
server — the same two the team AI keys use, already set on staging and prod.

### Optional environment overrides (operators only)

| Name | Effect |
|---|---|
| `LEARN_DISABLED=1` | Forces the classroom off whatever the admin switch says. |
| `LEARN_EVENTS` | Extra classes as JSON (`scripts/learn_hash_passcode.py` prints it). Shown read-only in admin. |
| `LEARN_TOKEN_SECRET`, `LEARN_GATEWAY_KEY`, `LEARN_AI_MODELS` | When set, used instead of the admin value, and the admin control says "server setting". |
| `LEARN_AI_CONCURRENCY` | AI calls in flight per worker, 1–7 (default 4). |

No passcode, and no hash of a real passcode, belongs in this repo. Tests use made-up ones.

## Turning it off

1. `/admin/learn` → the switch (Firestore `learn_config/global`, read through a 5-second
   cache per worker, so allow ~5 s). Posts a Slack audit line.
2. `fly secrets set LEARN_DISABLED=1` — the floor; the admin switch cannot override it.
   Only needed if the admin page itself is unreachable.

Off means `503 {error: "disabled"}` for unlock, progress and generate, including for tokens
handed out earlier. `status` and `admin/*` keep working. If Firestore can't be read, the
last known value is used (default: on).

## What is stored

One `learn_sessions` doc per student per join: class, lesson, first name, level, state,
last error **type and line**, counts (runs, stories, error streak, seconds since the last
level), raised hand, joined / last seen, `expires_at` (+24 h). `save_progress` writes an
allowlist of fields — **never** code, prompts, answers or stories, and none of those are
logged. Docs past `expires_at` are deleted when someone joins or the roster is read;
"Clear roster" deletes a class on demand. `expires_at` is a real timestamp, so a Firestore
TTL policy on it also works.

## Sized for one classroom (40 students, one public IP)

- Unlock 120/min per IP. Generate 6/min and 60 total per student, 300/min per IP.
  Progress 30/min per student. In-memory, per worker.
- **AI lane**: at most `LEARN_AI_CONCURRENCY` (4) gateway calls in flight per worker. A
  request that finds the lane full gets `429 busy` at once instead of holding one of the
  machine's 16 request threads; the browser retries quietly. The lane is taken BEFORE the
  per-student limits so those retries don't use up a student's allowance.
- The settings read is single-flight. It is also the first Firestore call every learn
  request makes, so a class joining a cold worker starts with one Firestore call, not
  eight at once.

Local load test, 40 students joining and generating at the same instant, gunicorn
2 workers × 8 threads, stub gateway answering in 1–3 s: 40/40 joined in 1.0 s; 120/120
stories over three rounds, slowest 16.4 s; `/api/health` 336/336 OK (median 7 ms).

## Adding a lesson

Add a row to `LESSONS` in `learn_service.py` (`levels` + `system_prompt`) ; it then
shows in the lesson list when adding a class on `/admin/learn`. The frontend half is one folder under
`src/components/Learn/lessons/` plus a registry row.

## Tests

`python -m pytest api/learn/tests` (fake Firestore, mocked gateway, no network).
