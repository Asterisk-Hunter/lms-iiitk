"""Offline unit tests for lms-iiitk (no network, no live LMS needed).

Run from the repo root:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import lms  # noqa: E402
import mcp_server  # noqa: E402

BASE = "https://lms.example.test"


class DateTests(unittest.TestCase):
    def test_parse_moodle_dt_full(self):
        dt = lms.parse_moodle_dt("Friday, 1 January 2027, 2:00 PM")
        self.assertEqual(lms.iso(dt), "2027-01-01T14:00:00+05:30")

    def test_parse_moodle_dt_short_and_empty(self):
        self.assertEqual(lms.iso(lms.parse_moodle_dt("Wed, 6 Jan 2027, 6:00 PM")),
                         "2027-01-06T18:00:00+05:30")
        self.assertIsNone(lms.parse_moodle_dt(""))
        self.assertIsNone(lms.parse_moodle_dt("not a date"))

    def test_from_unix(self):
        self.assertEqual(lms.from_unix(0), "1970-01-01T05:30:00+05:30")
        self.assertIsNone(lms.from_unix("nope"))

    def test_dates_block(self):
        html = (
            '<div data-region="activity-dates">'
            "<div>Opened: Sunday, 1 August 2027, 10:00 AM</div>"
            "<div>Due: Friday, 1 January 2027, 2:00 PM</div>"
            "</div>"
        )
        block = lms.parse_dates_block(lms.parse_html(html))
        self.assertEqual(block["opened"]["iso"], "2027-08-01T10:00:00+05:30")
        self.assertEqual(block["due"]["iso"], "2027-01-01T14:00:00+05:30")
        self.assertEqual(lms._flat_dates(block), {
            "opened": "2027-08-01T10:00:00+05:30", "due": "2027-01-01T14:00:00+05:30",
        })


class CourseParserTests(unittest.TestCase):
    COURSE_HTML = """
    <html><body><div id="region-main">
      <h1>Data Warehousing and Data Mining</h1>
      <ul>
        <li class="section course-section" data-for="section" data-id="10" data-number="0">
          <h3 class="sectionname">Lecture Slides</h3>
          <ul>
            <li class="activity activity-wrapper modtype_folder" data-for="cmitem" data-id="501">
              <div class="activity-item" data-activityname="Module-1">
                <a class="aalink" href="/mod/folder/view.php?id=501">
                  <span class="instancename">Module-1<span class="accesshide"> Folder</span></span>
                </a>
                <div data-region="activity-dates">
                  <div>Opened: Monday, 1 September 2027, 9:00 AM</div>
                </div>
              </div>
            </li>
            <li class="activity activity-wrapper modtype_assign" data-for="cmitem" data-id="6602">
              <div class="activity-item" data-activityname="Lab-2">
                <a class="aalink" href="/mod/assign/view.php?id=6602">
                  <span class="instancename">Lab-2: Special Data Types in R</span>
                </a>
                <div data-region="activity-dates">
                  <div>Due: Friday, 1 January 2027, 2:00 PM</div>
                </div>
              </div>
            </li>
            <li class="activity activity-wrapper modtype_quiz" data-for="cmitem" data-id="5919">
              <div class="activity-item" data-activityname="Quiz Batch1">
                <a class="aalink" href="/mod/quiz/view.php?id=5919">
                  <span class="instancename">Quiz Batch1</span>
                </a>
                <div data-region="activity-dates">
                  <div>Opened: Tuesday, 15 September 2027, 2:45 PM</div>
                  <div>Closed: Tuesday, 15 September 2027, 3:00 PM</div>
                </div>
              </div>
            </li>
          </ul>
        </li>
      </ul>
    </div></body></html>
    """

    def test_parse_course_page(self):
        parsed = lms.parse_course_page(self.COURSE_HTML, BASE)
        self.assertEqual(parsed["name"], "Data Warehousing and Data Mining")
        self.assertEqual(len(parsed["sections"]), 1)
        sec = parsed["sections"][0]
        self.assertEqual(sec["id"], "10")
        self.assertEqual(sec["number"], "0")
        self.assertEqual(sec["title"], "Lecture Slides")
        self.assertEqual([a["cmid"] for a in sec["activities"]], ["501", "6602", "5919"])
        folder, assign, quiz = parsed["activities"]
        self.assertEqual(folder["mod"], "folder")
        self.assertEqual(folder["url"], "/mod/folder/view.php?id=501")
        self.assertEqual(folder["dates"], {"opened": "2027-09-01T09:00:00+05:30"})
        self.assertEqual(assign["mod"], "assign")
        self.assertEqual(assign["name"], "Lab-2: Special Data Types in R")
        self.assertEqual(assign["dates"], {"due": "2027-01-01T14:00:00+05:30"})
        self.assertEqual(quiz["dates"], {"opened": "2027-09-15T14:45:00+05:30",
                                         "closed": "2027-09-15T15:00:00+05:30"})

    def test_parse_course_page_tolerates_empty_html(self):
        parsed = lms.parse_course_page("<html><body></body></html>", BASE)
        self.assertEqual(parsed["sections"], [])
        self.assertEqual(parsed["activities"], [])


class AssignParserTests(unittest.TestCase):
    SUBMITTED_HTML = """
    <html><body>
      <a href="/course/view.php?id=197">CSS321-B1</a>
      <div data-region="activity-information" data-activityname="Lab-2: Special Data Types">
        <div data-region="activity-dates">
          <div>Opened: Monday, 1 December 2026, 9:00 AM</div>
          <div>Due: Friday, 1 January 2027, 2:00 PM</div>
        </div>
      </div>
      <table class="submissionstatustable">
        <tr><th>Submission status</th><td class="submissionstatussubmitted">Submitted for grading</td></tr>
        <tr><th>Grading status</th><td>Not graded</td></tr>
        <tr><th>Time remaining</th><td>Assignment was submitted 1 day 14 hours early</td></tr>
        <tr><th>Last modified</th><td>Wednesday, 30 December 2026, 12:00 AM</td></tr>
        <tr><th>Submission comments</th><td>Comments (0)</td></tr>
        <tr><th>File submissions</th><td>
          <a href="https://lms.example.test/pluginfile.php/1/mod_assign/submission/DM_lab_2.pdf">DM_lab_2.pdf</a>
        </td></tr>
      </table>
      <div id="intro">
        <p>Submit your lab answer as a PDF.</p>
        <a href="https://lms.example.test/pluginfile.php/1/mod_assign/intro/questions.pdf">questions.pdf</a>
      </div>
      <button>Edit submission</button>
      <button>Remove submission</button>
    </body></html>
    """

    NOT_SUBMITTED_HTML = """
    <html><body>
      <div data-region="activity-information" data-activityname="CE1">
        <div data-region="activity-dates">
          <div>Due: Wednesday, 6 January 2027, 6:00 PM</div>
        </div>
      </div>
      <table class="submissionstatustable">
        <tr><th>Submission status</th><td class="submissionstatusnotsubmitted">No submissions have been made yet</td></tr>
        <tr><th>Time remaining</th><td>6 days 18 hours remaining</td></tr>
      </table>
      <div id="intro"><p>Class exercise 1.</p></div>
      <button>Add submission</button>
    </body></html>
    """

    def test_submitted_assignment(self):
        a = lms.parse_assign_page(self.SUBMITTED_HTML, "6602", BASE)
        self.assertTrue(a["ok"])
        self.assertEqual(a["cmid"], "6602")
        self.assertEqual(a["name"], "Lab-2: Special Data Types")
        self.assertEqual(a["course"], "CSS321-B1")
        self.assertEqual(a["state"], "submitted")
        self.assertTrue(a["submitted"])
        self.assertEqual(a["due"], "2027-01-01T14:00:00+05:30")
        self.assertEqual(a["grading_status"], "Not graded")
        self.assertEqual(a["time_remaining"], "Assignment was submitted 1 day 14 hours early")
        self.assertNotIn("Submission comments", a["status"])
        self.assertEqual(a["attachments"], [{
            "filename": "questions.pdf",
            "url": "https://lms.example.test/pluginfile.php/1/mod_assign/intro/questions.pdf",
        }])
        self.assertEqual(a["submitted_files"][0]["filename"], "DM_lab_2.pdf")
        self.assertTrue(a["can_edit_submission"])
        self.assertFalse(a["can_add_submission"])
        self.assertIn("Edit submission", a["buttons"])
        self.assertIn("Submit your lab answer as a PDF.", a["description_text"])

    def test_not_submitted_assignment(self):
        a = lms.parse_assign_page(self.NOT_SUBMITTED_HTML, "6607", BASE)
        self.assertEqual(a["state"], "not_submitted")
        self.assertFalse(a["submitted"])
        self.assertTrue(a["can_add_submission"])
        self.assertFalse(a["can_edit_submission"])
        self.assertEqual(a["time_remaining"], "6 days 18 hours remaining")
        self.assertEqual(a["url"], BASE + "/mod/assign/view.php?id=6607")

    def test_draft_state(self):
        html = ('<table class="submissionstatustable"><tr><th>Submission status</th>'
                '<td class="submissionstatusdraft">Draft (not submitted)</td></tr></table>')
        a = lms.parse_assign_page(html, "1", BASE)
        self.assertEqual(a["state"], "draft")
        self.assertFalse(a["submitted"])

    def test_editsubmission_action_marks_can_edit(self):
        html = '<form><input type="hidden" name="action" value="editsubmission"></form>'
        self.assertTrue(lms.parse_assign_page(html, "1", BASE)["can_edit_submission"])


class ForumGradesTests(unittest.TestCase):
    def test_forum_page_with_posts(self):
        html = """
        <div id="discussion-list-5">
          <table>
            <tr data-discussionid="77">
              <td class="topic">
                <a href="/mod/forum/discuss.php?d=77" title="Welcome to CSS321">Welcome...</a>
              </td>
              <td class="author">
                <div class="author-info">
                  <div>Teacher Name</div>
                  <time data-timestamp="1700000000">x</time>
                </div>
              </td>
              <td class="replies"><span>3 replies</span></td>
              <td class="lastpost"><time data-timestamp="1700003600">y</time></td>
            </tr>
          </table>
        </div>
        """
        f = lms.parse_forum_page(html, BASE)
        self.assertFalse(f["no_posts"])
        self.assertEqual(f["count"], 1)
        d = f["discussions"][0]
        self.assertEqual(d["id"], "77")
        self.assertEqual(d["subject"], "Welcome to CSS321")
        self.assertEqual(d["url"], "/mod/forum/discuss.php?d=77")
        self.assertEqual(d["started_by"], "Teacher Name")
        self.assertEqual(d["replies"], 3)
        self.assertEqual(d["started_at"], "2023-11-15T03:43:20+05:30")
        self.assertEqual(d["last_post_at"], "2023-11-15T04:43:20+05:30")

    def test_forum_page_no_posts(self):
        html = '<div id="discussion-list-5"><p class="forumnodiscuss">There are no discussion topics yet</p></div>'
        f = lms.parse_forum_page(html, BASE)
        self.assertTrue(f["no_posts"])
        self.assertEqual(f["count"], 0)

    def test_grades_page(self):
        html = """
        <table>
          <tr><th>Course name</th><th>Grade</th></tr>
          <tr><td><a href="/grade/report/user/index.php?id=197">Data Warehousing</a></td><td>A</td></tr>
          <tr><td><a href="/grade/report/user/index.php?id=198">Computer Networks</a></td><td>-</td></tr>
        </table>
        """
        rows = lms.parse_grades_page(html)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], {"course_id": 197, "course": "Data Warehousing",
                                   "grade": "A", "grade_raw": "A"})
        self.assertEqual(rows[1], {"course_id": 198, "course": "Computer Networks",
                                   "grade": None, "grade_raw": "-"})

    def test_login_error_dedupes_and_handles_missing(self):
        html = ('<div id="loginerrormessage" class="alert alert-danger">'
                'Invalid login, please try again Invalid login, please try again</div>')
        self.assertEqual(lms.parse_login_error(html), "Invalid login, please try again")
        self.assertIsNone(lms.parse_login_error("<html><body>no error</body></html>"))


class FolderQuizTests(unittest.TestCase):
    FOLDER_HTML = """
    <html><body><div id="region-main">
      <div data-region="activity-information" data-activityname="Module-1"></div>
      <div id="intro"><p>Chapter 1 slides</p></div>
      <a href="https://lms.example.test/pluginfile.php/1/mod_folder/content/0/a.pdf">a.pdf</a>
      <a href="https://lms.example.test/pluginfile.php/1/mod_folder/content/0/b.pdf">b.pdf</a>
      <a href="https://lms.example.test/pluginfile.php/1/mod_folder/content/0/a.pdf">a.pdf again</a>
      <a href="/mod/folder/download_folder.php?id=501">Download all</a>
    </div></body></html>
    """

    QUIZ_HTML = """
    <html><body><div id="region-main">
      <div data-region="activity-information" data-activityname="Quiz Batch1">
        <div data-region="activity-dates">
          <div>Opened: Tuesday, 15 September 2026, 2:45 PM</div>
          <div>Closed: Tuesday, 15 September 2026, 3:00 PM</div>
        </div>
      </div>
      <div class="quizinfo"><p>Attempts allowed: 1</p><p>Time limit: 30 mins</p></div>
      <div id="intro"><p>Answer all questions.</p>
        <a href="https://lms.example.test/pluginfile.php/1/mod_quiz/intro/rules.pdf">rules.pdf</a>
      </div>
      <a href="/mod/quiz/attempt.php?attempt=5&amp;cmid=5919">Continue the last attempt</a>
      <a href="/mod/quiz/review.php?attempt=5&amp;cmid=5919">Review</a>
      <div>Grade: 4.00 out of 5.00</div>
    </div></body></html>
    """

    def test_folder_page(self):
        fp = lms.parse_folder_page(self.FOLDER_HTML, BASE)
        self.assertEqual(fp["name"], "Module-1")
        self.assertEqual([f["filename"] for f in fp["files"]], ["a.pdf", "b.pdf"])
        self.assertEqual(fp["download_all_url"], "/mod/folder/download_folder.php?id=501")
        self.assertIn("Chapter 1 slides", fp["description_text"])

    def test_quiz_page(self):
        q = lms.parse_quiz_page(self.QUIZ_HTML, "5919", BASE)
        self.assertTrue(q["ok"])
        self.assertEqual(q["name"], "Quiz Batch1")
        self.assertEqual(q["opened"], "2026-09-15T14:45:00+05:30")
        self.assertEqual(q["closed"], "2026-09-15T15:00:00+05:30")
        self.assertEqual(q["attempts_allowed"], "1")
        self.assertIn("Attempts allowed: 1", q["info"])
        self.assertEqual(q["attachments"][0]["filename"], "rules.pdf")
        self.assertEqual(len(q["attempt_or_review_links"]), 2)
        self.assertEqual(q["url"], BASE + "/mod/quiz/view.php?id=5919")
        self.assertTrue(any("Grade: 4.00" in line for line in q["status_lines"]))

    def test_strip_html(self):
        self.assertEqual(lms._strip_html("<p>Hi <b>there</b></p>"), "Hi there")
        self.assertEqual(lms._strip_html(None), "")


class SubmitFormTests(unittest.TestCase):
    EDIT_HTML = """
    <html><body>
      <div data-region="activity-information" data-activityname="Lab-2"></div>
      <form method="post" action="https://lms.example.test/mod/assign/view.php">
        <input type="hidden" name="lastmodified" value="1700000000">
        <input type="hidden" name="id" value="6602">
        <input type="hidden" name="userid" value="189">
        <input type="hidden" name="action" value="savesubmission">
        <input type="hidden" name="sesskey" value="abc123">
        <input type="hidden" name="_qf__mod_assign_submission_form" value="1">
        <input type="hidden" name="mform_isexpanded_id_submissionheader" value="1">
        <input type="hidden" name="files_filemanager" value="16139337">
        <input type="checkbox" name="notify" value="1">
        <input type="checkbox" name="notify_me" value="1" checked>
        <select name="format"><option value="x">X</option><option value="y" selected>Y</option></select>
        <textarea name="onlinetext_editor[text]">Hello</textarea>
        <input type="submit" name="submitbutton" value="Save changes">
        <input type="submit" name="cancel" value="Cancel">
      </form>
      <script>
        var init = {"itemid":16139337,"list":[{"filename":"DM_lab_2.pdf","filepath":"/","filesize":1234}],"filecount":1,
          "repositories":{"5":{"id":"5","name":"Upload a file","type":"upload"}},
          "context":{"id":12458},"maxfiles":1,"maxbytes":"1073741824","accepted_types":[".pdf"],
          "client_id":"6b35462d8c086"};
      </script>
    </body></html>
    """

    CONFIRM_HTML = """
    <html><body>
      <form method="post" action="https://lms.example.test/mod/assign/view.php">
        <input type="hidden" name="id" value="6602">
        <input type="hidden" name="action" value="submit">
        <input type="hidden" name="sesskey" value="abc123">
        <input type="submit" name="submitbutton" value="Submit assignment">
      </form>
    </body></html>
    """

    def test_filemanager_options(self):
        fm = lms.parse_filemanager_options(self.EDIT_HTML)
        self.assertEqual(fm["maxfiles"], 1)
        self.assertEqual(fm["maxbytes"], 1073741824)
        self.assertEqual(fm["accepted_types"], [".pdf"])
        self.assertEqual(fm["context_id"], 12458)
        self.assertEqual(fm["upload_repo_id"], 5)
        self.assertEqual(fm["client_id"], "6b35462d8c086")
        self.assertEqual(fm["itemid"], 16139337)

    def test_draft_files(self):
        files = lms.parse_draft_files(self.EDIT_HTML, "16139337")
        self.assertEqual(files, [{"filename": "DM_lab_2.pdf", "filepath": "/", "size": 1234}])
        self.assertEqual(lms.parse_draft_files(self.EDIT_HTML, "999"), [])

    def test_parse_assign_edit_form(self):
        form = lms.parse_assign_edit_form(self.EDIT_HTML, "6602", BASE)
        self.assertIsNotNone(form)
        self.assertEqual(form["action_url"], BASE + "/mod/assign/view.php")
        self.assertEqual(form["itemid"], "16139337")
        self.assertEqual(form["button"], {"name": "submitbutton", "value": "Save changes"})
        fields = dict(form["fields"])
        self.assertEqual(fields["action"], "savesubmission")
        self.assertEqual(fields["sesskey"], "abc123")
        self.assertEqual(fields["files_filemanager"], "16139337")
        self.assertEqual(fields["notify_me"], "1")
        self.assertNotIn("notify", fields)  # unchecked checkbox is not submitted
        self.assertEqual(fields["format"], "y")
        self.assertEqual(fields["onlinetext_editor[text]"], "Hello")
        self.assertEqual(form["existing_draft_files"][0]["filename"], "DM_lab_2.pdf")

    def test_parse_assign_edit_form_absent(self):
        self.assertIsNone(lms.parse_assign_edit_form("<form><input name='x' value='1'></form>", "1", BASE))

    def test_submit_button_variants(self):
        form = lms.parse_html('<form><button type="submit" name="go" value="Go">Go</button></form>').find("form")
        self.assertEqual(lms._form_submit_button(form), ("go", "Go"))
        form2 = lms.parse_html('<form><button type="button">Nope</button></form>').find("form")
        self.assertIsNone(lms._form_submit_button(form2))

    def test_find_assign_confirm_form(self):
        confirm = lms.find_assign_confirm_form(self.CONFIRM_HTML)
        self.assertIsNotNone(confirm)
        fields = dict(confirm["fields"])
        self.assertEqual(fields["action"], "submit")
        self.assertEqual(confirm["button"], {"name": "submitbutton", "value": "Submit assignment"})
        self.assertIsNone(lms.find_assign_confirm_form(self.EDIT_HTML))


class MiscHelperTests(unittest.TestCase):
    def test_extract_cmid(self):
        self.assertEqual(lms._extract_cmid("6607"), "6607")
        self.assertEqual(lms._extract_cmid("https://x/mod/assign/view.php?id=6607&action=x"), "6607")
        with self.assertRaises(lms.LmsError) as ctx:
            lms._extract_cmid("not-an-id")
        self.assertEqual(ctx.exception.code, "invalid_argument")

    def test_url_for_rejects_other_hosts(self):
        client = lms.Lms(base_url=BASE, session_file=os.path.join(tempfile.gettempdir(), "nonexistent-lms-session.json"))
        self.assertEqual(client.url_for("/my/"), BASE + "/my/")
        self.assertEqual(client.url_for("https://lms.example.test/my/"), BASE + "/my/")
        with self.assertRaises(lms.LmsError) as ctx:
            client.url_for("https://evil.example.com/steal")
        self.assertEqual(ctx.exception.code, "external_url")

    def test_lms_error_to_dict(self):
        e = lms.LmsError("code", "msg", {"a": 1})
        self.assertEqual(e.to_dict(), {"ok": False, "error": "code", "message": "msg", "detail": {"a": 1}})


class McpServerTests(unittest.TestCase):
    def test_catalog_has_all_tools(self):
        names = {t["name"] for t in mcp_server.TOOLS}
        for expected in ("lms_whoami", "lms_deadlines", "lms_submit", "lms_materials",
                         "lms_quiz", "lms_messages", "lms_download", "lms_ical_url"):
            self.assertIn(expected, names)
        self.assertEqual(len(names), len(mcp_server.TOOLS))
        for t in mcp_server.TOOLS:
            self.assertEqual(t["inputSchema"]["type"], "object")
            self.assertTrue(t["description"])

    def test_build_argv_submit_is_dry_run_by_default(self):
        tool = mcp_server.TOOLS_BY_NAME["lms_submit"]
        argv = mcp_server.build_argv(tool, {"cmid": "6607", "files": ["a.pdf", "b.txt"]})
        self.assertEqual(argv, ["submit", "6607", "--file", "a.pdf", "--file", "b.txt"])
        self.assertNotIn("--confirm", argv)

    def test_build_argv_submit_flags(self):
        tool = mcp_server.TOOLS_BY_NAME["lms_submit"]
        argv = mcp_server.build_argv(tool, {
            "cmid": "6602", "files": ["a.pdf"], "replace": True, "resubmit": True, "confirm": True,
        })
        self.assertEqual(argv, ["submit", "6602", "--file", "a.pdf", "--replace", "--resubmit", "--confirm"])

    def test_build_argv_validation(self):
        tool = mcp_server.TOOLS_BY_NAME["lms_submit"]
        with self.assertRaises(ValueError):
            mcp_server.build_argv(tool, {"cmid": "6607"})
        with self.assertRaises(ValueError):
            mcp_server.build_argv(tool, {"cmid": "6607", "files": []})
        with self.assertRaises(ValueError):
            mcp_server.build_argv(tool, {"cmid": "6607", "files": ["a"], "bogus": 1})
        with self.assertRaises(ValueError):
            mcp_server.build_argv(tool, {"cmid": "6607", "files": "not-a-list"})

    def test_build_argv_deadlines_flags(self):
        tool = mcp_server.TOOLS_BY_NAME["lms_deadlines"]
        argv = mcp_server.build_argv(tool, {"days": 14, "all_courses": True, "no_status": False})
        self.assertEqual(argv, ["deadlines", "--days", "14", "--all-courses"])

    def test_call_tool_with_fake_cli(self):
        with tempfile.TemporaryDirectory() as td:
            fake = os.path.join(td, "fake_lms.py")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("import sys, json\n"
                         "print(json.dumps({'ok': True, 'argv': sys.argv[1:]}))\n")
            res = mcp_server.call_tool("lms_submit", {"cmid": "6607", "files": ["a.pdf"]},
                                       script=fake)
            self.assertFalse(res["isError"])
            payload = json.loads(res["content"][0]["text"])
            self.assertEqual(payload["argv"], ["submit", "6607", "--file", "a.pdf", "--compact"])

            bad = os.path.join(td, "bad_lms.py")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("import sys, json\n"
                         "print(json.dumps({'ok': False, 'error': 'login_failed', 'message': 'nope'}))\n"
                         "sys.exit(1)\n")
            res2 = mcp_server.call_tool("lms_whoami", {}, script=bad)
            self.assertTrue(res2["isError"])
            self.assertEqual(json.loads(res2["content"][0]["text"])["error"], "login_failed")

    def test_handle_message_protocol(self):
        init = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        })
        self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init["result"]["serverInfo"]["name"], "lms-iiitk")
        self.assertIn("capabilities", init["result"])
        self.assertIsNone(mcp_server.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertEqual(mcp_server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})["result"], {})
        listed = mcp_server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        self.assertEqual(len(listed["result"]["tools"]), len(mcp_server.TOOLS))
        unknown = mcp_server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "nope"})
        self.assertEqual(unknown["error"]["code"], -32601)
        bad_tool = mcp_server.handle_message({
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "lms_missing", "arguments": {}},
        })
        self.assertEqual(bad_tool["error"]["code"], -32602)

    def test_serve_handshake_lines(self):
        with tempfile.TemporaryDirectory() as td:
            fake = os.path.join(td, "fake_lms.py")
            with open(fake, "w", encoding="utf-8") as fh:
                fh.write("import sys, json\n"
                         "print(json.dumps({'ok': True, 'who': 'stub'}))\n")
            lines = "\n".join([
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                            "params": {"name": "lms_whoami", "arguments": {}}}),
                "not json",
            ]) + "\n"
            out = io.StringIO()
            old_stdout = sys.stdout
            try:
                rc = mcp_server.serve(stdin=io.StringIO(lines), stdout=out, script=fake)
            finally:
                sys.stdout = old_stdout
            self.assertEqual(rc, 0)
            responses = [json.loads(x) for x in out.getvalue().strip().splitlines()]
            self.assertEqual(len(responses), 3)  # notification produces no response
            self.assertEqual(responses[0]["id"], 1)
            self.assertEqual(responses[1]["id"], 2)
            self.assertEqual(json.loads(responses[1]["result"]["content"][0]["text"])["who"], "stub")
            self.assertEqual(responses[2]["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
