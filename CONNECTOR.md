# IIITK LMS — Connector Specification (for Meta Muse)

This document is written for an AI agent (Muse) that is building a **custom connector + skill**
for the IIIT Kottayam UG Moodle LMS (`https://lmsug24.iiitkottayam.ac.in`) using the
`lms-iiitk` CLI in this repository.

- Source: <https://github.com/Asterisk-Hunter/lms-iiitk>
- Single-file script: `lms.py` (Python 3.9+, standard library only, **no pip dependencies**)
- **Everything is READ-ONLY.** There are no write tools. Never attempt to submit, edit, or
  delete anything on the LMS.

---

## 1. Install (in the Muse VM)

Prefer the single-file install (no build step, no packages):

```bash
python3 --version   # need 3.9+; install python3 via the distro if missing
mkdir -p ~/.local/bin
curl -fsSL https://raw.githubusercontent.com/Asterisk-Hunter/lms-iiitk/main/lms.py \
  -o ~/.local/bin/lms-iiitk
chmod +x ~/.local/bin/lms-iiitk
~/.local/bin/lms-iiitk --version     # -> lms-iiitk 1.0.0
```

Alternative: `pip install git+https://github.com/Asterisk-Hunter/lms-iiitk`
(installs the `lms-iiitk` console command; same code).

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
  `course`/`assignment` ≈ 1 s). Allow a 60 s timeout per invocation.
- Do not run more than one invocation at the same time. Do not loop commands; a normal check
  uses a handful of calls.
- The CLI never exposes the LMS password in output. Do not cat `session.json`.
- The LMS host is `lmsug24.iiitkottayam.ac.in`; the CLI refuses other hosts.

## 4. Tools to expose (all classified **Read**)

Run each mapping to one connector tool. Parse stdout as JSON. Exit 0 = `{"ok": true, ...}`,
exit 1 = `{"ok": false, "error": "...", "message": "..."}` (surface `message` to the user and
do not retry blindly).

### 4.1 `lms_whoami`
- Command: `lms-iiitk whoami`
- Purpose: verify credentials/session. Returns `userid`, `name`, `authenticated`, `session_saved_at`.

### 4.2 `lms_courses`
- Command: `lms-iiitk courses` (optional `--classification all|inprogress|future|past`)
- Returns: `count`, `current_count`, `courses[]`: `{id, shortname, fullname, start_date, end_date, status: "current"|"past"|"upcoming", url}`.
- Use to resolve "my DWD course" → course id (e.g. CSS321 → 197).

### 4.3 `lms_course`
- Command: `lms-iiitk course <course_id>`
- Returns: `name`, `activity_count`, `sections[]`: `{id, number, title, activities[]}`
  where each activity is `{cmid, mod, name, url, dates:{opened?, due?, closes?, closed?}}`
  (+ optional `availability`). `mod` is one of assign, quiz, forum, resource, folder, url,
  feedback, etc. Dates are IST ISO-8601 strings.
- Use for course material, finding lab PDFs/slides (resource/folder), quiz windows, etc.

### 4.4 `lms_deadlines`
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

### 4.5 `lms_assignment`
- Command: `lms-iiitk assignment <cmid>` (also accepts a `/mod/assign/view.php?id=...` URL)
- Returns: `cmid, name, course, course_url, url, opened, due, dates{}, status{label: value},
  state, submitted, grading_status, time_remaining, last_modified,
  can_add_submission, can_edit_submission, attachments[{filename, url}],
  submitted_files[{filename, url}], description_text, buttons[]`.
- `attachments` are the teacher's files (question PDFs). Pass their `url` to `lms_download`.

### 4.6 `lms_download`
- Command: `lms-iiitk download "<url>" --dir "<download_dir>"`
- Accepts absolute LMS URLs or paths: `pluginfile.php/...`, `/mod/resource/view.php?id=...`
  (redirects are followed), attachments, submissions.
- Returns: `{path, filename, bytes, content_type, url}` — the saved local file path.
- Refuses non-LMS URLs and HTML responses (`not_a_file`): use `lms_read` for pages.
- Suggested folder: `~/lms-files/<course_shortname>/...`

### 4.7 `lms_announcements`
- Command: `lms-iiitk announcements` (flags: `--all-courses`, `--verbose`)
- Returns: `forums_checked`, `with_posts`, `announcements[]`:
  `{course_id, course, course_shortname, forum_cmid, forum_name, forum_url, count,
    discussions[{id, subject, url, started_by, started_at, last_post_at, replies}]}`
- Courses with no posts are omitted. Read a full thread with `lms_read <discussion url>`.

### 4.8 `lms_grades`
- Command: `lms-iiitk grades`
- Returns: `grades[]`: `{course_id, course, grade, grade_raw}` (`grade` null = not published yet) + `note`.

### 4.9 `lms_calendar`
- Command: `lms-iiitk calendar --month YYYY-MM` (default: current month) — optional `--course <id>`
- Returns: `month`, `events[]`: `{name, mod, time, url, overdue, event_type}`.

### 4.10 `lms_notifications`
- Command: `lms-iiitk notifications --limit 20` (max 50)
- Returns: `unread_count`, `notifications[]`: `{id, subject, time, time_ago, read, component,
  eventtype, url, message}` — submission receipts, grading notifications, forum posts, etc.
- Good for "what changed since yesterday?" and "did anything get graded?".

### 4.11 `lms_read`
- Command: `lms-iiitk read "<path-or-url>" --max-chars 8000` (+ `--links` to list links)
- Fetches any LMS page as logged-in user and returns `{url, title, text, text_length, truncated, links[]}`.
- Use for forum threads (`/mod/forum/discuss.php?d=<id>`), folder pages
  (`/mod/folder/view.php?id=<cmid>`, text + file links), feedback pages, quiz info, etc.

### 4.12 `lms_ical_url` (optional, sensitive)
- Command: `lms-iiitk ical-url` (flags `--what all|courses|categories|groups|user`,
  `--period recentupcoming|weeknow|monthnow|monthnext`)
- Returns `{url, what, period, note}`. The URL embeds a **per-user secret token** and gives
  read access to the calendar (iCal feed). Only show it to the user / store it as a secret;
  never send it to third parties or logs.
- Use only if the user wants to subscribe their calendar app.

## 5. Error codes (surface `message`; do not brute-force retry)

`not_authenticated` (no session & no credentials), `login_failed` (bad username/password),
`network_error`, `http_error`, `external_url` (refused non-LMS URL), `not_a_file` (HTML page
returned by download), `invalid_argument`, `file_too_large`, `unexpected_error`.
On `login_failed`: tell the user the LMS username/password may have changed; do not retry
more than once.

## 6. Suggested skill: `iiitk-lms`

Create/save a skill that tells Muse when and how to use the connector:

**Triggers:** "LMS", "Moodle", "due", "deadline", "assignment", "lab", "submission",
"announcement", "slides", "course", "grades", "what do I have today/this week",
"what's pending", or any course code (CSS321, CSS322, CSE321, CSE322, ISC323-B2, ...).

**Workflow A — Deadline check / reminders (daily)**
1. `lms-iiitk deadlines --days 14`.
2. Group by urgency: **overdue** (`is_overdue`), **due in <24h**, **due in <72h**, **this week**.
3. Only items with `state != "submitted"` are pending; praise/skip submitted ones but mention
   if grading is still pending only when asked.
4. Report each pending item as: course shortname — name — due (`due_ist`) — time remaining —
   link. Keep it short and scannable.
5. New announcements/notifications: if the user asks "anything new", run `lms-iiitk
   notifications --limit 20` (compare `id`/`time` with what you already told them) and
   `lms-iiitk announcements`.
6. If the user wants reminders, create a reminder for each upcoming deadline **24h before**
   `due` (and mention if that time has already passed).

**Workflow B — "Help me with this lab / assignment"**
1. Find the item: `lms-iiitk deadlines --days 14` (or `lms-iiitk course <id>`).
2. `lms-iiitk assignment <cmid>` → read `description_text` and `attachments[]`.
3. `lms-iiitk download <attachment url> --dir ~/lms-files/<course_shortname>/<cmid>/` → open the
   PDF/files and actually read them.
4. Help the user: explain, draft a solution/script (e.g. R code for CSS321 labs), check
   requirements, produce the deliverable file in the workspace.
5. State clearly: the connector is read-only — **the user must upload the submission** on the
   LMS link (`url` in the deadline item).

**Workflow C — Study material**
1. `lms-iiitk course <id>` → locate `resource`/`folder` activities.
2. `lms-iiitk read "/mod/folder/view.php?id=<cmid>" --links` to list folder contents, or
   `lms-iiitk download "/mod/resource/view.php?id=<cmid>" --dir ...` for a single file.
3. Summarize / answer questions from the slides and PDFs.

## 7. Verification checklist (run after wiring up)

Run in order; each must exit 0 with `"ok": true`:

1. `lms-iiitk --version`
2. `lms-iiitk whoami` → `authenticated: true`, a `name`
3. `lms-iiitk courses` → `count >= 1`, `current_count >= 1`
4. `lms-iiitk course <id of a current course>` → `activity_count >= 1`
5. `lms-iiitk deadlines --days 30` → `errors: []` (list may be empty)
6. `lms-iiitk assignment <cmid from the most recent deadline>` → `ok: true`, `attachments`
7. `lms-iiitk download <first attachment url> --dir /tmp/lms-test` → `bytes > 0`, file exists
8. `lms-iiitk announcements` → `errors: []`
9. `lms-iiitk grades`, `lms-iiitk calendar`, `lms-iiitk notifications --limit 5`
10. `lms-iiitk read "/my/" --max-chars 500`

If `login_failed`: ask the user to re-check the two secrets via the credential prompt.
If `download` returns `not_a_file` on a real attachment URL, report it (do not silently skip).

## 8. Guardrails

- Read-only. Never look for a way to submit/write. If asked "submit it for me", say the
  connector is read-only and give the user the LMS link to upload manually.
- Do not store or echo `LMS_PASSWORD`, `session.json`, or the iCal URL.
- Keep request volume low: at most ~1 command per few seconds; no polling loops.
- If the user asks something outside the tool set (e.g. chat/messages with classmates,
  attendance), say it is not covered — don't scrape random pages looking for it.
