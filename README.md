# lms-iiitk

CLI + MCP connector for the **IIIT Kottayam UG LMS** (Moodle 4.x at
<https://lmsug24.iiitkottayam.ac.in>). Standard library only, JSON output.
Built to be wrapped as a **custom connector / skill by an AI agent** such as Meta Muse, or
plugged into any MCP client via the bundled stdio server.

> Unofficial. Not affiliated with IIIT Kottayam. Read-only by default: the only write command is
> `submit`, which is a dry-run unless `--confirm` is passed and refuses already-submitted work
> unless `--resubmit` is given. It never edits, deletes, posts or sends messages.

## What it does

| Command | What you get |
|---|---|
| `deadlines` | Upcoming/overdue assignments & quizzes across your current courses, with submission state, time remaining, grading status |
| `assignment <cmid>` | One assignment: opened/due, submission status, attachments to download, submitted files, description |
| `course <id>` | Sections and all activities (assign, quiz, forum, resource, folder, url, feedback) with dates and links |
| `courses` | Enrolled courses with current/past status |
| `materials <course_id> [--download DIR]` | Every resource/folder file in a course, with filenames + URLs; `--download` saves them all |
| `quiz <cmid>` | Quiz window (opened/closed), attempts allowed, intro, attempt/review links, attachments |
| `download <url>` | Download assignment attachments, lab PDFs, slides, resources, submissions (follows Moodle redirects) |
| `submit <cmid> --file F [--file F2] [--replace] [--resubmit] [--confirm]` | Upload file(s) to an assignment. **Dry-run by default** (prints plan + checks constraints); `--confirm` actually uploads and submits |
| `announcements` | Course announcement forums that have posts |
| `messages [--limit N] [--unread]` | Moodle message conversations with the latest messages (read-only) |
| `grades` | Grade overview across all courses |
| `calendar [--month YYYY-MM]` | Month calendar events |
| `notifications [--limit N]` | Recent Moodle notifications (submission receipts, grading, forum posts) |
| `ical-url` | Moodle iCal subscription URL (contains your secret authtoken) |
| `read <path-or-url>` | Readable text (+ `--links`) of any LMS page, e.g. a forum thread |
| `whoami` / `login` / `logout` | Session checks |

## Install

Needs **Python 3.9+** (no third-party packages).

```bash
# Option A: pip (adds `lms-iiitk` and `lms-iiitk-mcp` commands)
pip install git+https://github.com/Asterisk-Hunter/lms-iiitk

# Option B: single files, no install
mkdir -p ~/.local/bin
curl -fsSL https://raw.githubusercontent.com/Asterisk-Hunter/lms-iiitk/main/lms.py -o ~/.local/bin/lms-iiitk
chmod +x ~/.local/bin/lms-iiitk
python3 ~/.local/bin/lms-iiitk --version
```

For the MCP server, also fetch `mcp_server.py` next to `lms.py` (or `pip install` and run
`python3 -m mcp_server`):

```bash
curl -fsSL https://raw.githubusercontent.com/Asterisk-Hunter/lms-iiitk/main/mcp_server.py -o ~/.local/bin/mcp_server.py
```

## Auth

The LMS has **no API** (Moodle web services are disabled), so the CLI logs in like a browser:
`GET /login/index.php` → parse CSRF `logintoken` → `POST username/password` → reuse the
`MoodleSession` cookie.

```bash
export LMS_USERNAME='2024BCSxxxx'
export LMS_PASSWORD='...'
lms-iiitk whoami
```

- Credentials are read from `LMS_USERNAME` / `LMS_PASSWORD` only when a login is needed.
- The session cache lives in `~/.lms-iiitk/session.json` (cookie + sesskey, mode 600).
  Moodle sessions expire after ~8h idle; the CLI re-logs in automatically and retries once.
- A failed login exits 1 with `{"ok": false, "error": "login_failed", ...}`.
- Never commit your password or the session file. The `ical-url` output contains a per-user
  secret token (`authtoken=...`) — treat it like a password.

## Examples

```bash
lms-iiitk deadlines --days 30 --compact
```

```json
{"ok": true, "count": 2, "deadlines": [
  {"mod": "assign", "course_shortname": "CSS321-B1", "cmid": "6602",
   "name": "Lab-2: Special Data Types in R - ...", "due": "2027-01-01T14:00:00+05:30",
   "due_ist": "Fri 01 Jan 2027, 02:00 PM IST", "due_in_hours": 38.8, "is_overdue": false,
   "state": "not_submitted", "submission_status": "No submissions have been made yet",
   "time_remaining": "1 day 14 hours remaining", "attachment_count": 1,
   "url": "https://lmsug24.iiitkottayam.ac.in/mod/assign/view.php?id=6602", "...": "..."}
]}
```

```bash
# 1. find what's due, 2. open it, 3. download the PDF questions
lms-iiitk deadlines --days 14 --compact
lms-iiitk assignment 6602 --compact
lms-iiitk download 'https://lmsug24.iiitkottayam.ac.in/pluginfile.php/.../Lab2_R%20....pdf?forcedownload=1' --dir ./lab2

# every resource + folder file in a course, saved locally
lms-iiitk materials 197 --download ./css321

# guarded submission: this only prints the plan (no change on the LMS)
lms-iiitk submit 6607 --file ./CE1.pdf --compact
# after checking the plan, actually upload + submit
lms-iiitk submit 6607 --file ./CE1.pdf --confirm --compact

# read a quiz window / attempts, and recent messages
lms-iiitk quiz 5919 --compact
lms-iiitk messages --limit 5 --unread --compact
```

Output contract: `{"ok": true, ...}` on stdout (exit 0), or
`{"ok": false, "error": "<code>", "message": "..."}` (exit 1).
`--compact` (single-line JSON) can go before or after the sub-command.

### Submission guardrails (`submit`)

- **Dry-run is the default.** Without `--confirm` nothing is uploaded or changed; you get the plan,
  the target assignment/state, the files, the filemanager constraints (`maxfiles`, `maxbytes`,
  `accepted_types`) and any pre-existing draft files.
- `--confirm` uploads the files into the Moodle draft area and saves the submission form, then
  confirms the "Submit assignment" form if Moodle leaves it in draft state.
- Already-submitted assignments are refused (`already_submitted`) unless `--resubmit` is passed.
- Existing draft files are kept unless `--replace` is passed; exceeding `maxfiles` fails with
  `too_many_files`, oversized files with `file_too_large`.
- The real network save/submit round-trip after `--confirm` has not been exercised against a live
  assignment in this repo's test runs (it would mutate a real submission); everything up to and
  including the actual draft-file upload endpoint has been live-verified.

## MCP server

`mcp_server.py` exposes the CLI as 18 MCP tools over stdio (JSON-RPC 2.0, newline-delimited):
`lms_whoami`, `lms_login`, `lms_logout`, `lms_courses`, `lms_course`, `lms_deadlines`,
`lms_assignment`, `lms_download`, `lms_announcements`, `lms_grades`, `lms_calendar`,
`lms_notifications`, `lms_ical_url`, `lms_read`, `lms_materials`, `lms_quiz`, `lms_messages`,
`lms_submit`. Every tool shells out to `lms.py --compact` and returns its JSON as text content.

```json
{
  "mcpServers": {
    "lms-iiitk": {
      "command": "python3",
      "args": ["/home/you/.local/bin/mcp_server.py"],
      "env": {"LMS_USERNAME": "2024BCSxxxx", "LMS_PASSWORD": "..."}
    }
  }
}
```

`lms_submit` in MCP is a dry-run unless `confirm=true` is passed in the tool arguments.
`python3 mcp_server.py --list-tools` prints the catalog; `--version` prints the version.

## How it works

- **AJAX API** (`/lib/ajax/service.php?sesskey=...`) for: enrolled courses, monthly calendar,
  notifications, message conversations.
- **HTML parsing** (stdlib `html.parser`) for course pages, assignment pages, forums, grades,
  folders, quizzes, and the assignment submission form.
- **File endpoints**: `pluginfile.php` (downloads), `repository_ajax.php?action=upload` (draft
  uploads, used only by `submit --confirm`).
- **iCal export** (POST `/calendar/export.php`) for `ical-url`.
- Every request stays on the LMS host; `download` refuses non-LMS URLs.

## Notes & limits

- Scraping target is Moodle 4.3 with the `degrade` theme; a theme/version change could break
  parsers (covered by the `read` fallback + tests).
- `deadlines` defaults to current courses (courses that ended more than 7 days ago are skipped
  unless `--all-courses`).
- "Submitted" comes from the assignment's submission status table. A teacher can still reopen
  or regrade.
- No search command (the LMS has global search disabled), no attendance (no attendance modules),
  no sending messages, no forum posting, no editing/deleting anything, and no full message
  history beyond the latest messages Moodle returns per conversation.

## Development

Pure parser functions in `lms.py` (`parse_course_page`, `parse_assign_page`, `parse_forum_page`,
`parse_grades_page`, `parse_folder_page`, `parse_quiz_page`, `parse_assign_edit_form`, ...) are
tested offline against synthetic HTML fixtures:

```bash
python3 -m unittest discover -s tests -v
```

Run `python3 lms.py --help` for all flags.

MIT licensed. See [CONNECTOR.md](CONNECTOR.md) for the Muse connector spec and
[MUSE_PROMPT.md](MUSE_PROMPT.md) for the setup message.
