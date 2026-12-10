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
| `GET /api/learn/admin/config` | `volunteer.admin` | Switch state + setup checklist (booleans, never values). |
| `POST /api/learn/admin/kill-switch` `{disabled}` | `volunteer.admin` | Turn the classroom off / on. |

The class token goes in `Authorization: Bearer …` (the only header CORS allows for this).
Errors are always `{error: <code>, message: <friendly sentence>}` — never a stack trace,
key, URL or provider text. `busy` and `rate_limited` also carry `retry_after` in the BODY:
a cross-origin page cannot read the `Retry-After` header.

## Secrets (Fly)

| Name | What | Missing means |
|---|---|---|
| `LEARN_EVENTS` | JSON: `{"<class-slug>": {"hash": "<passcode hash>", "lesson": "story"}}` | nobody can join |
| `LEARN_TOKEN_SECRET` | signs class tokens (any long random string) | nobody can join |
| `LEARN_GATEWAY_KEY` | LiteLLM key used for stories | Level 5 says "AI unavailable" |
| `LEARN_AI_MODELS` | optional, comma list tried in order (default `gpt-oss-120b,kimi-k2.7-code`) | default |
| `LEARN_AI_CONCURRENCY` | optional, AI calls in flight per worker, 1–7 (default 4) | default |
| `LEARN_DISABLED` | `1` forces the classroom off whatever the admin switch says | on |

`/api/health` reports `learn_events_configured`, `learn_token_configured`,
`learn_gateway_configured` (true/false only).

### Set up or rotate a class passcode

```
python scripts/learn_hash_passcode.py --event cic-2026-dec --lesson story
```

It asks for the passcode without echoing it and prints the `LEARN_EVENTS` JSON to paste into
`fly secrets set LEARN_EVENTS='…'`. `--merge '<current json>'` keeps the other classes.
Passcodes are compared after trimming, collapsing spaces and lower-casing, so "Blue  Otter"
on the board works as "blue otter". Changing the hash locks out new joins at once; students
already in keep their token until it expires (4 h) — use the switch to stop them sooner.
Rotating `LEARN_TOKEN_SECRET` ends every session immediately.

No passcode, and no hash of a real passcode, belongs in this repo. Tests use
`test-passcode-123`.

### The gateway key

`python scripts/mint_learn_gateway_key.py` prints what it would create (alias
`learn-cic-2026-dec`, $5 budget, 30 days); `--apply` mints it and needs `LITELLM_MASTER_KEY`.
**The $5 budget is the hard cost stop** — the limits below are per process.

## Turning it off

1. `/admin/learn` → the switch (Firestore `learn_config/global`, read through a 5-second
   cache per worker, so allow ~5 s). Posts a Slack audit line.
2. `fly secrets set LEARN_DISABLED=1` — the floor; the admin switch cannot override it.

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
- The switch read is single-flight. It is also the first Firestore call every learn
  request makes, so a class joining a cold worker starts with one Firestore call, not
  eight at once.

Local load test, 40 students joining and generating at the same instant, gunicorn
2 workers × 8 threads, stub gateway answering in 1–3 s: 40/40 joined in 1.0 s; 120/120
stories over three rounds, slowest 16.4 s; `/api/health` 336/336 OK (median 7 ms).

## Adding a lesson

Add a row to `LESSONS` in `learn_service.py` (`levels` + `system_prompt`) and a class in
`LEARN_EVENTS` that points at it. The frontend half is one folder under
`src/components/Learn/lessons/` plus a registry row.

## Tests

`python -m pytest api/learn/tests` (fake Firestore, mocked gateway, no network).
