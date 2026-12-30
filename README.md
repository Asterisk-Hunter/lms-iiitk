# lms-iiitk

Read-only command-line connector for the **IIIT Kottayam UG LMS** (Moodle 4.x at
<https://lmsug24.iiitkottayam.ac.in>). One Python file, standard library only, JSON output.
Built to be wrapped as a **custom connector / skill by an AI agent** such as Meta Muse.

> Unofficial. Not affiliated with IIIT Kottayam. Read-only: it never submits, edits or deletes
> anything on the LMS.

## What it does

| Command | What you get |
|---|---|
| `deadlines` | Upcoming/overdue assignments & quizzes across your current courses, with submission state, time remaining, grading status |
| `assignment <cmid>` | One assignment: opened/due, submission status, attachments to download, description |
| `course <id>` | Sections and all activities (assign, quiz, forum, resource, folder, url, feedback) with dates and links |
| `courses` | Enrolled courses with current/past status |
| `download <url>` | Download assignment attachments, lab PDFs, slides, resources (follows Moodle redirects) |
| `announcements` | Course announcement forums that have posts |
| `grades` | Grade overview across all courses |
| `calendar [--month YYYY-MM]` | Month calendar events |
| `notifications` | Recent Moodle notifications (submission receipts, grading, forum posts) |
| `ical-url` | Moodle iCal subscription URL (contains your secret authtoken) |
| `read <path-or-url>` | Readable text (+ `--links`) of any LMS page, e.g. a forum thread |
| `whoami` / `login` / `logout` | Session checks |

## Install

Needs **Python 3.9+** (no third-party packages).

```bash
# Option A: pip (adds the `lms-iiitk` command)
pip install git+https://github.com/Asterisk-Hunter/lms-iiitk

# Option B: single file, no install
mkdir -p ~/.local/bin
curl -fsSL https://raw.githubusercontent.com/Asterisk-Hunter/lms-iiitk/main/lms.py -o ~/.local/bin/lms-iiitk
chmod +x ~/.local/bin/lms-iiitk
python3 ~/.local/bin/lms-iiitk --version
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
```

Output contract: `{"ok": true, ...}` on stdout (exit 0), or
`{"ok": false, "error": "<code>", "message": "..."}` (exit 1).
`--compact` (single-line JSON) can go before or after the sub-command.

## How it works

- **AJAX API** (`/lib/ajax/service.php?sesskey=...`) for: enrolled courses, monthly calendar,
  notifications.
- **HTML parsing** (stdlib `html.parser`) for course pages, assignment pages, forums, grades.
- **iCal export** (POST `/calendar/export.php`) for `ical-url`.
- Every request stays on the LMS host; `download` refuses non-LMS URLs.

## Notes & limits

- Scraping target is Moodle 4.3 with the `degrade` theme; a theme/version change could break
  parsers (covered by the `read` fallback + tests).
- `deadlines` defaults to current courses (courses that ended more than 7 days ago are skipped
  unless `--all-courses`).
- "Submitted" comes from the assignment's submission status table. A teacher can still reopen
  or regrade.
- No write/submission support by design.

## Development

`lms.py` has pure parser functions (`parse_course_page`, `parse_assign_page`, `parse_forum_page`,
`parse_grades_page`) you can test offline with saved HTML. Run `python3 lms.py --help` for flags.

MIT licensed. See [CONNECTOR.md](CONNECTOR.md) for the Muse connector spec and
[MUSE_PROMPT.md](MUSE_PROMPT.md) for the setup message.
