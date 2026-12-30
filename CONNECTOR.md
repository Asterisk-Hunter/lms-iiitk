# IIITK LMS — Connector Specification (for Meta Muse)

This document is written for an AI agent (Muse) that is building a **custom connector + skill**
for the IIIT Kottayam UG Moodle LMS (`https://lmsug24.iiitkottayam.ac.in`) using the
`lms-iiitk` CLI in this repository.

- Source: <https://github.com/Asterisk-Hunter/lms-iiitk>
- Single-file script: `lms.py` (Python 3.9+, standard library only, **no pip dependencies**)
- Optional MCP server: `mcp_server.py` (same directory; exposes the same 18 operations as MCP tools)
- **Read-only by default.** The only write tool is `lms_submit`, which is a dry-run unless the
  user explicitly asks and confirms. Never edit, delete, post, send messages or change anything
  else on the LMS.

---

## 1. Install (in the Muse VM)

Prefer the single-file install (no build step, no packages):

```bash
python3 --version   # need 3.9+; install python3 via the distro if missing
mkdir -p ~/.local/bin
curl -fsSL https://raw.githubusercontent.com/Asterisk-Hunter/lms-iiitk/main/lms.py \
  -o ~/.local/bin/lms-iiitk
chmod +x ~/.local/bin/lms-iiitk
~/.local/bin/lms-iiitk --version     # -> lms-iiitk 1.1.0
```

Alternative: `pip install git+https://github.com/Asterisk-Hunter/lms-iiitk`
(installs the `lms-iiitk` console command and the `lms-iiitk-mcp` MCP launcher; same code).

Optional MCP route: also fetch `mcp_server.py` into `~/.local/bin/` and point an MCP client at
`python3 ~/.local/bin/mcp_server.py` (see section 9). Muse's custom connector can also wrap the
CLI directly without MCP — either works.

Optional: put `~/.local/bin` on `PATH` or just call the full path / `python3 ~/.local/bin/lms-iiitk`.
If the VM has no `curl`, use `python3 -c "import urllib.request; urllib.request.urlretrieve('https://raw.githubusercontent.com/Asterisk-Hunter/lms-iiitk/main/lms.py','lms.py')"`.

## 2. Secrets (use the Secure Credentials Store)

The connector needs exactly **two** secrets — the same login used on the LMS website:

| Secret name | Meaning |
|---|---|
| `LMS_USERNAME` | Roll-number style username (e.g. `2024BCS0120`) |
| `LMS_PASSWORD` | LMS password |

- Ask the user for them through the **credential prompt / Secure Credentials Store**, never in chat.
- Export them as environment variables for each command:
  `LMS_USERNAME=... LMS_PASSWORD=... lms-iiitk <command>` (the store injects the values;
  your code only sees the surrogate).
- **Never** echo, log, or put these values in command arguments (`--username/--password`
  exists for manual use only and is visible in process lists).

## 3. Session behaviour

- First command logs in like a browser: `GET /login/index.php` → CSRF `logintoken` → `POST`.
- The session is cached at `~/.lms-iiitk/session.json` (cookie + sesskey, mode 600).
  Moodle sessions expire after ~8h idle; the CLI automatically re-logs in with the env
  credentials and retries the request **once**.
- Typical latency: 1–4 s per command (`deadlines` ≈ 3 s, `announcements` ≈ 3.5 s,
  `course`/`assignment` ≈ 1 s; `materials --download` scales with file count). Allow a 60 s
  timeout per invocation (300 s for `materials --download`).
- Do not run more than one invocation at the same time. Do not loop commands; a normal check
  uses a handful of calls.
- The CLI never exposes the LMS password in output. Do not cat `session.json`.
- The LMS host is `lmsug24.iiitkottayam.ac.in`; the CLI refuses other hosts.

## 4. Tools to expose

Run each mapping to one connector tool. Parse stdout as JSON. Exit 0 = `{"ok": true, ...}`,
exit 1 = `{"ok": false, "error": "...", "message": "..."}` (surface `message` to the user and
do not retry blindly).

All tools are **Read** except **4.16 `lms_submit`** (guarded write — see its rules).

### 4.1 `lms_whoami` (Read)
- Command: `lms-iiitk whoami`
- Purpose: verify credentials/session. Returns `userid`, `name`, `authenticated`, `session_saved_at`.

### 4.2 `lms_courses` (Read)
- Command: `lms-iiitk courses` (optional `--classification all|inprogress|future|past`)
- Returns: `count`, `current_count`, `courses[]`: `{id, shortname, fullname, start_date, end_date, status: "current"|"past"|"upcoming", url}`.
- Use to resolve "my DWD course" → course id (e.g. CSS321 → 197).

### 4.3 `lms_course` (Read)
- Command: `lms-iiitk course <course_id>`
- Returns: `name`, `activity_count`, `sections[]`: `{id, number, title, activities[]}`
  where each activity is `{cmid, mod, name, url, dates:{opened?, due?, closes?, closed?}}`
  (+ optional `availability`). `mod` is one of assign, quiz, forum, resource, folder, url,
  feedback, etc. Dates are IST ISO-8601 strings.
- Use for course material, finding lab PDFs/slides (resource/folder), quiz windows, etc.

### 4.4 `lms_deadlines` (Read)
- Command: `lms-iiitk deadlines --days <N> --past-days <N>` (defaults: `--days 60 --past-days 7`)
- Extra flags: `--course <id>`, `--all-courses`, `--no-status`
- Returns: `generated_at`, `count`, `window`, `courses_checked`, `errors[]`, `deadlines[]` sorted
  by due time. Each item:
  `{cmid, mod, course_id, course, course_shortname, name, opened, due, due_ist, due_in_hours,
    is_overdue, state: "submitted"|"not_submitted"|"draft"|"unknown",
    submission_status, grading_status, time_remaining, last_modified,
    can_add_submission, can_edit_submission, attachment_count, url}`
  (`due_in_hours` is negative when overdue; quiz items only have `state: "unknown"`.)
- Primary tool for reminders and "what's due / what's left".

### 4.5 `lms_assignment` (Read)
- Command: `lms-iiitk assignment <cmid>` (also accepts a `/mod/assign/view.php?id=...` URL)
- Returns: `cmid, name, course, course_url, url, opened, due, dates{}, status{label: value},
  state, submitted, grading_status, time_remaining, last_modified,
  can_add_submission, can_edit_submission, attachments[{filename, url}],
  submitted_files[{filename, url}], description_text, buttons[]`.
- `attachments` are the teacher's files (question PDFs). Pass their `url` to `lms_download`.

### 4.6 `lms_download` (Read)
- Command: `lms-iiitk download "<url>" --dir "<download_dir>"`
- Accepts absolute LMS URLs or paths: `pluginfile.php/...`, `/mod/resource/view.php?id=...`
  (redirects are followed), attachments, submissions.
- Returns: `{path, filename, bytes, content_type, url}` — the saved local file path.
- Refuses non-LMS URLs and HTML responses (`not_a_file`): use `lms_read` for pages.
- Suggested folder: `~/lms-files/<course_shortname>/...`

### 4.7 `lms_announcements` (Read)
- Command: `lms-iiitk announcements` (flags: `--all-courses`, `--verbose`)
- Returns: `forums_checked`, `with_posts`, `announcements[]`:
  `{course_id, course, course_shortname, forum_cmid, forum_name, forum_url, count,
    discussions[{id, subject, url, started_by, started_at, last_post_at, replies}]}`
- Courses with no posts are omitted. Read a full thread with `lms_read <discussion url>`.

### 4.8 `lms_grades` (Read)
- Command: `lms-iiitk grades`
- Returns: `grades[]`: `{course_id, course, grade, grade_raw}` (`grade` null = not published yet) + `note`.

### 4.9 `lms_calendar` (Read)
- Command: `lms-iiitk calendar --month YYYY-MM` (default: current month) — optional `--course <id>`
- Returns: `month`, `events[]`: `{name, mod, time, url, overdue, event_type}`.

### 4.10 `lms_notifications` (Read)
- Command: `lms-iiitk notifications --limit 20` (max 50)
- Returns: `unread_count`, `notifications[]`: `{id, subject, time, time_ago, read, component,
  eventtype, url, message}` — submission receipts, grading notifications, forum posts, etc.
- Good for "what changed since yesterday?" and "did anything get graded?".

### 4.11 `lms_read` (Read)
- Command: `lms-iiitk read "<path-or-url>" --max-chars 8000` (+ `--links` to list links)
- Fetches any LMS page as logged-in user and returns `{url, title, text, text_length, truncated, links[]}`.
- Use for forum threads (`/mod/forum/discuss.php?d=<id>`), folder pages
  (`/mod/folder/view.php?id=<cmid>`, text + file links), feedback pages, quiz info, etc.

### 4.12 `lms_ical_url` (Read, sensitive)
- Command: `lms-iiitk ical-url` (flags `--what all|courses|categories|groups|user`,
  `--period recentupcoming|weeknow|monthnow|monthnext`)
- Returns `{url, what, period, note}`. The URL embeds a **per-user secret token** and gives
  read access to the calendar (iCal feed). Only show it to the user / store it as a secret;
  never send it to third parties or logs.
- Use only if the user wants to subscribe their calendar app.

### 4.13 `lms_materials` (Read)
- Command: `lms-iiitk materials <course_id>` (optional `--download "<dir>"`)
- Purpose: the fastest way to get every slide / PDF / resource in a course.
- Returns: `course_id, course, resource_count, folder_count, url_count, materials[]`
  where each item is `{cmid, mod: "resource"|"folder"|"url", section, name, url}`
  and `folder` items also carry `files[{filename, url}]` and optional `download_all_url`.
- With `--download DIR`, returns `download: {dir, saved_count, error_count, files[{name, path,
  bytes, content_type}], errors[]}` and saves every resource + folder file into `DIR`.
- Note: folder listing costs one extra page fetch per folder; allow up to 300 s for big courses
  with `--download`.

### 4.14 `lms_quiz` (Read)
- Command: `lms-iiitk quiz <cmid>` (also accepts a `/mod/quiz/view.php?id=...` URL)
- Returns: `cmid, name, url, opened, closed, dates{}, attempts_allowed, info[],
  status_lines[], attachments[{filename, url}], attempt_or_review_links[{text, url}],
  description_text`.
- Shows the quiz window, how many attempts are allowed, and whether an attempt/review exists.
- **It does not start, answer or submit quizzes** — tell the user to take the quiz on the LMS.

### 4.15 `lms_messages` (Read)
- Command: `lms-iiitk messages --limit 3` (flags: `--limit 1..20`, `--unread`)
- Returns: `count, conversation_counts, conversations[]`: `{id, name, type:
  "individual"|"group"|"self", member_count, members[{id, name, is_self}], unread,
  unread_count, is_favourite, messages[{id, from, from_self, text, time}]}`.
- Message bodies are the **latest** messages Moodle returns per conversation (usually the most
  recent one or few); this is not a full history browser.
- **It cannot send messages.** If the user wants to reply, give them the LMS Messages link.

### 4.16 `lms_submit` (Guarded write — highest-scrutiny tool)
- Command (dry-run): `lms-iiitk submit <cmid> --file <path> [--file <path2>]`
- Command (real): `lms-iiitk submit <cmid> --file <path> --confirm`
  (add `--replace` to swap existing draft files, `--resubmit` to overwrite an already-submitted
  assignment)
- **Dry-run is the default and changes nothing.** Returns: `ok, dry_run: true, cmid,
  assignment, course, due, current_state, existing_draft_files[], replace_existing, files[],
  constraints{maxfiles, maxbytes, accepted_types}, warnings[], plan[], next_step, url`.
- With `--confirm`: uploads file(s) into the Moodle draft area, saves the submission form, then
  submits the "Submit assignment" confirmation form if Moodle leaves it as a draft. Returns
  `dry_run: false, state, submitted, submission_status, time_remaining, grading_status`.
  If the assignment still is not `submitted`, `ok` is false with `error: "submit_failed"`.
- Refusals: `already_submitted` (needs `--resubmit`), `too_many_files` (exceeded `maxfiles`;
  existing draft files count unless `--replace`), `file_too_large`, `file_not_found`,
  `submission_locked` (no editable submission form).
- **When Muse may call it:**
  1. Only when the user explicitly asks to submit a specific file to a specific assignment.
  2. First run the dry-run and show the user: assignment name/course, file name(s) + byte size,
     constraints/warnings, existing draft files, and that it will submit for grading.
  3. Only after the user confirms that exact plan, run again with `--confirm`.
  4. Never pass `--confirm` on your own initiative, in a recurring task, or by inferring intent
     from "help me finish my lab". Never use `--resubmit` unless the user explicitly asks to
     replace an already-submitted file.
  5. Report the final `state`/`submitted` honestly; if not submitted, give the LMS `url`.

## 5. Error codes (surface `message`; do not brute-force retry)

`not_authenticated` (no session & no credentials), `login_failed` (bad username/password),
`network_error`, `http_error`, `external_url` (refused non-LMS URL), `not_a_file` (HTML page
returned by download), `invalid_argument`, `file_too_large`, `file_not_found`,
`submission_locked`, `already_submitted`, `too_many_files`, `upload_failed`, `submit_failed`,
`unexpected_error`.
On `login_failed`: tell the user the LMS username/password may have changed; do not retry
more than once.

## 6. Suggested skill: `iiitk-lms`

Create/save a skill that tells Muse when and how to use the connector:

**Triggers:** "LMS", "Moodle", "due", "deadline", "assignment", "lab", "submission",
"announcement", "slides", "course", "grades", "quiz", "messages", "what do I have
today/this week", "what's pending", or any course code (CSS321, CSS322, CSE321, CSE322,
ISC323-B2, ...).

**Workflow A — Deadline check / reminders (daily)**
1. `lms-iiitk deadlines --days 14`.
2. Group by urgency: **overdue** (`is_overdue`), **due in <24h**, **due in <72h**, **this week**.
3. Only items with `state != "submitted"` are pending; praise/skip submitted ones but mention
   if grading is still pending only when asked.
4. Report each pending item as: course shortname — name — due (`due_ist`) — time remaining —
   link. Keep it short and scannable.
5. New announcements/notifications: if the user asks "anything new", run `lms-iiitk
   notifications --limit 20` (compare `id`/`time` with what you already told them),
   `lms-iiitk announcements` and `lms-iiitk messages --unread`.
6. If the user wants reminders, create a reminder for each upcoming deadline **24h before**
   `due` (and mention if that time has already passed).

**Workflow B — "Help me with this lab / assignment"**
1. Find the item: `lms-iiitk deadlines --days 14` (or `lms-iiitk course <id>`).
2. `lms-iiitk assignment <cmid>` → read `description_text` and `attachments[]`.
3. `lms-iiitk download <attachment url> --dir ~/lms-files/<course_shortname>/<cmid>/` → open the
   PDF/files and actually read them.
4. Help the user: explain, draft a solution/script (e.g. R code for CSS321 labs), check
   requirements, produce the deliverable file in the workspace.
5. If the user explicitly asks to submit it, follow the `lms_submit` confirmation flow in
   4.16 (dry-run → show plan → user confirms → `--confirm` → report state). Otherwise give the
   LMS link and let the user upload it.

**Workflow C — Study material**
1. `lms-iiitk materials <id>` → lists every resource and folder file in the course
   (or `--download ~/lms-files/<course_shortname>/` to fetch them all at once).
2. For a single file: `lms-iiitk download "/mod/resource/view.php?id=<cmid>" --dir ...`.
3. Summarize / answer questions from the slides and PDFs.

**Workflow D — Quiz / messages / grades**
- Quiz schedule/questions: `lms-iiitk quiz <cmid>` (window, attempts, attachments). Taking the
  quiz is always manual on the LMS.
- "Any LMS messages?": `lms-iiitk messages --limit 5` (read-only; sending is manual).
- "How did I do?": `lms-iiitk grades`; "what changed?": `lms-iiitk notifications --limit 20`.

## 7. Verification checklist (run after wiring up)

Run in order; each must exit 0 with `"ok": true` (except `submit` dry-run on an
already-submitted item, which exits 1 with `already_submitted` — that is expected):

1. `lms-iiitk --version` → `lms-iiitk 1.1.0`
2. `lms-iiitk whoami` → `authenticated: true`, a `name`
3. `lms-iiitk courses` → `count >= 1`, `current_count >= 1`
4. `lms-iiitk course <id of a current course>` → `activity_count >= 1`
5. `lms-iiitk deadlines --days 30` → `errors: []` (list may be empty)
6. `lms-iiitk assignment <cmid from the most recent deadline>` → `ok: true`, `attachments`
7. `lms-iiitk download <first attachment url> --dir /tmp/lms-test` → `bytes > 0`, file exists
8. `lms-iiitk materials <id of a course with resources/folders>` → `materials` non-empty
9. `lms-iiitk quiz <cmid of any quiz>` → `ok: true`, `name`
10. `lms-iiitk announcements` → `errors: []`
11. `lms-iiitk messages --limit 3` → `ok: true`, `conversations` array
12. `lms-iiitk grades`, `lms-iiitk calendar`, `lms-iiitk notifications --limit 5`
13. `lms-iiitk read "/my/" --max-chars 500`
14. `lms-iiitk submit <cmid of a pending assignment> --file <any existing small file>` →
    `dry_run: true` and the file is NOT uploaded (this is the default safe behaviour).
15. If using the MCP server: `python3 mcp_server.py --list-tools` → `tool_count: 18`.

If `login_failed`: ask the user to re-check the two secrets via the credential prompt.
If `download` returns `not_a_file` on a real attachment URL, report it (do not silently skip).

## 8. Guardrails

- **Read-only by default.** Use `lms_submit` only through its 4.16 confirmation flow; never
  call `--confirm` on your own, never `--resubmit` unless explicitly asked. No deletes, no
  forum posts, no message sending, no profile edits.
- Do not fabricate submissions, grades, attendance or message history; say what the tools do
  not cover.
- Do not store or echo `LMS_PASSWORD`, `session.json`, or the iCal URL.
- Keep request volume low: at most ~1 command per few seconds; no polling loops.
- If the user asks something outside the tool set (e.g. sending chat/messages, attendance),
  say it is not covered — don't scrape random pages looking for it.

## 9. MCP server (optional alternative to native connector tools)

`mcp_server.py` is a stdlib-only **stdio MCP server** (JSON-RPC 2.0, newline-delimited) that
exposes the same operations as 18 MCP tools: `lms_whoami`, `lms_login`, `lms_logout`,
`lms_courses`, `lms_course`, `lms_deadlines`, `lms_assignment`, `lms_download`,
`lms_announcements`, `lms_grades`, `lms_calendar`, `lms_notifications`, `lms_ical_url`,
`lms_read`, `lms_materials`, `lms_quiz`, `lms_messages`, `lms_submit`.

- Start: `python3 ~/.local/bin/mcp_server.py` (reads stdin, writes stdout; diagnostics on stderr).
- `--list-tools` prints the catalog as JSON; `--version` prints the version.
- Each tool shells out to `lms.py --compact` with the same env vars and session cache.
- `lms_submit` arguments: `{cmid, files: [paths], replace?, resubmit?, confirm?}` — `confirm`
  defaults to `false` (dry-run). Only pass `confirm: true` after the user approves the dry-run
  plan (same rules as 4.16).
