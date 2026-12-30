#!/usr/bin/env python3
"""
lms-iiitk - CLI connector for the IIIT Kottayam UG LMS (Moodle 4.x).

Purpose-built to be wrapped as a custom connector / skill / MCP server by an AI
agent (e.g. Meta Muse). Python 3.9+, standard library only.

Read-only by default. The only write command is `submit`, which is a dry-run
unless `--confirm` is passed and also refuses already-submitted work unless
`--resubmit` is given. There are no delete, edit-profile, post or message-send
commands.

Auth : LMS_USERNAME + LMS_PASSWORD env vars (Moodle web login, CSRF token).
        A session cookie cache is kept at ~/.lms-iiitk/session.json so repeated
        calls do not log in every time. Sessions last ~8h idle and are renewed
        automatically.

Output: JSON on stdout: {"ok": true, ...data}. Errors: {"ok": false, "error":
        "<code>", "message": "..."} with exit status 1.

Docs : see README.md and CONNECTOR.md in this repository. MCP: mcp_server.py.
"""
from __future__ import annotations

import argparse
import html as htmlmod
import http.cookiejar
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

VERSION = "1.1.0"
DEFAULT_BASE = "https://lmsug24.iiitkottayam.ac.in"
IST = timezone(timedelta(hours=5, minutes=30))
UA = "lms-iiitk-cli/" + VERSION + " (read-only Moodle deadline helper)"
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024


# --------------------------------------------------------------------------
# Errors and small helpers
# --------------------------------------------------------------------------

class LmsError(Exception):
    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}

    def to_dict(self) -> dict:
        d = {"ok": False, "error": self.code, "message": self.message}
        if self.detail:
            d["detail"] = self.detail
        return d


def collapse(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def now_ist() -> datetime:
    return datetime.now(IST)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(IST).isoformat(timespec="seconds")


def parse_moodle_dt(s: str | None) -> datetime | None:
    """Parse dates like 'Friday, 1 January 2027, 2:00 PM' as IST."""
    t = collapse(s)
    if not t:
        return None
    fmts = (
        "%A, %d %B %Y, %I:%M %p",
        "%A, %d %B %Y, %H:%M",
        "%a, %d %b %Y, %I:%M %p",
        "%d %B %Y, %I:%M %p",
        "%d %B %Y, %H:%M",
        "%A, %d %B %Y",
        "%d %B %Y",
    )
    for fmt in fmts:
        try:
            return datetime.strptime(t, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def from_unix(ts) -> str | None:
    try:
        return iso(datetime.fromtimestamp(int(ts), IST))
    except (TypeError, ValueError, OSError, OverflowError):
        return None


# --------------------------------------------------------------------------
# Minimal HTML DOM (html.parser based)
# --------------------------------------------------------------------------

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}
SKIP_TEXT_TAGS = {
    "script", "style", "noscript", "template", "svg", "head", "select", "option",
}
DEFAULT_SKIP_CLASSES = {
    "accesshide", "sr-only", "bulkselect", "hidden", "d-none",
}
BLOCK_TAGS = {
    "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section",
    "article", "header", "footer", "table", "ul", "ol", "pre", "blockquote",
    "nav", "form", "td", "th", "dt", "dd", "caption",
}


class Node:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag, attrs=None, parent=None):
        self.tag = tag  # None => text node, text stored in attrs["text"]
        self.attrs = attrs or {}
        self.children = []
        self.parent = parent

    # ---- basic accessors ----
    @property
    def classes(self) -> set:
        return set((self.attrs.get("class") or "").split())

    def get(self, key, default=None):
        return self.attrs.get(key, default)

    def iter(self):
        stack = [self]
        while stack:
            n = stack.pop()
            yield n
            stack.extend(reversed(n.children))

    def find_all(self, tag=None, cls_contains=None, attrs_equal=None, pred=None, id=None):
        out = []
        for n in self.iter():
            if n is self or n.tag is None:
                continue
            if tag is not None and n.tag != tag:
                continue
            if id is not None and n.attrs.get("id") != id:
                continue
            if cls_contains is not None and cls_contains not in n.classes:
                continue
            if attrs_equal is not None:
                bad = False
                for k, v in attrs_equal.items():
                    if n.attrs.get(k) != v:
                        bad = True
                        break
                if bad:
                    continue
            if pred is not None and not pred(n):
                continue
            out.append(n)
        return out

    def find(self, tag=None, cls_contains=None, attrs_equal=None, pred=None, id=None):
        for n in self.iter():
            if n is self or n.tag is None:
                continue
            if tag is not None and n.tag != tag:
                continue
            if id is not None and n.attrs.get("id") != id:
                continue
            if cls_contains is not None and cls_contains not in n.classes:
                continue
            if attrs_equal is not None:
                bad = False
                for k, v in attrs_equal.items():
                    if n.attrs.get(k) != v:
                        bad = True
                        break
                if bad:
                    continue
            if pred is not None and not pred(n):
                continue
            return n
        return None

    # ---- text ----
    def text(self, skip_classes=DEFAULT_SKIP_CLASSES) -> str:
        parts = []

        def walk(n):
            if n.tag is None:
                parts.append(n.attrs.get("text", ""))
                return
            if n.tag in SKIP_TEXT_TAGS:
                return
            if skip_classes and (n.classes & skip_classes):
                return
            for c in n.children:
                walk(c)

        walk(self)
        return collapse("".join(parts))

    def readable_text(self, skip_classes=DEFAULT_SKIP_CLASSES) -> str:
        parts = []

        def walk(n):
            if n.tag is None:
                parts.append(n.attrs.get("text", ""))
                return
            if n.tag in SKIP_TEXT_TAGS:
                return
            if skip_classes and (n.classes & skip_classes):
                return
            if n.tag == "br":
                parts.append("\n")
                return
            block = n.tag in BLOCK_TAGS
            if block:
                parts.append("\n")
            for c in n.children:
                walk(c)
            if block:
                parts.append("\n")

        walk(self)
        lines = (collapse(x) for x in "".join(parts).split("\n"))
        return "\n".join(x for x in lines if x)


class _DomParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#document")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        node = Node(tag, {k.lower(): (v if v is not None else "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = Node(tag.lower(), {k.lower(): (v if v is not None else "") for k, v in attrs}, self.stack[-1])
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        tag = tag.lower()
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if data:
            self.stack[-1].children.append(Node(None, {"text": data}, self.stack[-1]))


def parse_html(text: str) -> Node:
    p = _DomParser()
    try:
        p.feed(text or "")
        p.close()
    except Exception:
        pass
    return p.root


# --------------------------------------------------------------------------
# Moodle page parsers (pure functions)
# --------------------------------------------------------------------------

def parse_dates_block(root: Node | None) -> dict:
    """Return {label_lower: {'iso': str|None, 'raw': str}} for a dates widget."""
    if root is None:
        return {}
    el = root.find(pred=lambda n: n.attrs.get("data-region") == "activity-dates"
                  or "activity-dates" in n.classes)
    if el is None:
        return {}
    out = {}
    for d in el.find_all("div"):
        txt = d.text()
        m = re.match(r"^\s*([A-Za-z][A-Za-z ]{1,20}?)\s*:\s*(.+)$", txt)
        if not m:
            continue
        label = m.group(1).strip().lower()
        val = m.group(2).strip()
        out[label] = {"iso": iso(parse_moodle_dt(val)), "raw": val}
    return out


def _flat_dates(d: dict) -> dict:
    return {k: v.get("iso") for k, v in d.items() if v.get("iso")}


def _parse_activity(act: Node, base: str) -> dict | None:
    cmid = act.attrs.get("data-id")
    if not cmid:
        return None
    mod = None
    for c in act.classes:
        if c.startswith("modtype_"):
            mod = c[len("modtype_"):]
            break
    item = act.find(cls_contains="activity-item")
    inst = act.find(cls_contains="instancename")
    name = inst.text() if inst is not None else ""
    if not name and item is not None:
        name = item.attrs.get("data-activityname") or ""
    if not name:
        nm = act.find(cls_contains="activityname")
        name = nm.text() if nm is not None else ""
    link = act.find("a", cls_contains="aalink")
    if link is None:
        link = act.find("a", pred=lambda n: "/mod/" in (n.attrs.get("href") or ""))
    href = link.attrs.get("href") if link is not None else None
    if not href and mod:
        href = f"{base}/mod/{mod}/view.php?id={cmid}"
    dates = parse_dates_block(act)
    avail_el = act.find(attrs_equal={"data-region": "availabilityinfo"}) or act.find(cls_contains="availabilityinfo")
    out = {
        "cmid": str(cmid),
        "mod": mod,
        "name": name,
        "url": href or "",
        "dates": _flat_dates(dates),
    }
    if avail_el is not None:
        av = avail_el.text()
        if av:
            out["availability"] = av[:300]
    return out


def parse_course_page(html_text: str, base: str = DEFAULT_BASE) -> dict:
    doc = parse_html(html_text)
    h1 = doc.find("h1")
    name = h1.text() if h1 is not None else ""
    if not name:
        t = doc.find("title")
        name = t.text() if t is not None else ""
    main = doc.find(id="region-main") or doc.find(pred=lambda n: n.tag == "body") or doc
    sections = []
    activities = []
    sec_nodes = main.find_all(
        "li",
        pred=lambda n: "course-section" in n.classes or n.attrs.get("data-for") == "section",
    )
    for sec in sec_nodes:
        h3 = sec.find("h3", cls_contains="sectionname")
        title = h3.text() if h3 is not None else ""
        if not title:
            tog = sec.find("a", pred=lambda n: n.attrs.get("data-for") == "sectiontoggler")
            if tog is not None:
                title = tog.attrs.get("aria-label") or ""
        sec_acts = []
        for act in sec.find_all(
            "li",
            pred=lambda n: n.attrs.get("data-for") == "cmitem" or "activity-wrapper" in n.classes,
        ):
            a = _parse_activity(act, base)
            if a:
                sec_acts.append(a)
                activities.append(a)
        sections.append({
            "id": sec.attrs.get("data-id"),
            "number": sec.attrs.get("data-number"),
            "title": title,
            "activities": sec_acts,
        })
    return {"name": name, "sections": sections, "activities": activities}


def parse_assign_page(html_text: str, cmid: str, base: str = DEFAULT_BASE) -> dict:
    doc = parse_html(html_text)
    info = doc.find(attrs_equal={"data-region": "activity-information"})
    name = None
    if info is not None:
        name = info.attrs.get("data-activityname")
    if not name:
        h1 = doc.find("h1")
        name = h1.text() if h1 is not None else ""
    dates = _flat_dates(parse_dates_block(info if info is not None else doc))

    status = {}
    state = "unknown"
    status_class = None
    tbl = doc.find(cls_contains="submissionstatustable")
    if tbl is not None:
        for tr in tbl.find_all("tr"):
            th = tr.find("th")
            td = tr.find("td")
            if th is None or td is None:
                continue
            label = th.text()
            val = td.text()
            if label == "Submission comments":
                continue
            status[label] = val
            if label == "Submission status":
                cls = td.classes
                status_class = sorted(c for c in cls if "submissionstatus" in c)
                if "submissionstatussubmitted" in cls or val.lower().startswith("submitted"):
                    state = "submitted"
                elif "submissionstatusdraft" in cls or "draft" in val.lower():
                    state = "draft"
                else:
                    state = "not_submitted"

    intro = doc.find(id="intro")
    attachments = []
    if intro is not None:
        for a in intro.find_all("a", pred=lambda n: "pluginfile.php" in (n.attrs.get("href") or "")):
            attachments.append({
                "filename": a.text() or a.attrs.get("title") or "attachment",
                "url": a.attrs.get("href"),
            })

    submitted_files = []
    if tbl is not None:
        for a in tbl.find_all("a", pred=lambda n: "pluginfile.php" in (n.attrs.get("href") or "")):
            if a.attrs.get("href") not in [x["url"] for x in submitted_files]:
                submitted_files.append({"filename": a.text() or "file", "url": a.attrs.get("href")})

    main = doc.find(id="region-main") or doc
    raw_labels = []
    for b in main.find_all("button"):
        t = b.text()
        if t:
            raw_labels.append(t)
    for i in main.find_all("input", pred=lambda n: (n.attrs.get("type") or "").lower() == "submit"):
        if i.attrs.get("value"):
            raw_labels.append(collapse(i.attrs.get("value")))
    labels = [x for x in raw_labels
              if len(x) <= 40 and ("submission" in x.lower() or x.lower() in ("save changes", "continue", "cancel"))]
    low = [x.lower() for x in labels]
    can_add = "add submission" in low
    can_edit = "edit submission" in low
    has_edit_action = doc.find(
        pred=lambda n: n.tag == "input" and n.attrs.get("name") == "action"
        and (n.attrs.get("value") or "").lower() == "editsubmission"
    ) is not None
    if has_edit_action:
        can_edit = True

    course = None
    course_url = None
    for a in doc.find_all("a", pred=lambda n: "/course/view.php?" in (n.attrs.get("href") or "")):
        course = a.text() or course
        course_url = a.attrs.get("href")
        break

    return {
        "ok": True,
        "cmid": str(cmid),
        "name": name,
        "course": course,
        "course_url": course_url,
        "url": f"{base}/mod/assign/view.php?id={cmid}",
        "opened": dates.get("opened"),
        "due": dates.get("due"),
        "dates": dates,
        "status": status,
        "status_class": status_class,
        "state": state,
        "submitted": state == "submitted",
        "grading_status": status.get("Grading status"),
        "time_remaining": status.get("Time remaining"),
        "last_modified": status.get("Last modified"),
        "can_add_submission": can_add,
        "can_edit_submission": can_edit,
        "attachments": attachments,
        "submitted_files": submitted_files,
        "description_text": intro.readable_text()[:3000] if intro is not None else "",
        "buttons": [x for x in labels if len(x) <= 40][:12],
    }


def parse_forum_page(html_text: str, base: str = DEFAULT_BASE) -> dict:
    doc = parse_html(html_text)
    container = doc.find(pred=lambda n: (n.attrs.get("id") or "").startswith("discussion-list-"))
    no_posts = False
    discussions = []
    if container is not None:
        if container.find(cls_contains="forumnodiscuss") is not None:
            no_posts = True
        for tr in container.find_all("tr", pred=lambda n: "data-discussionid" in n.attrs):
            did = tr.attrs.get("data-discussionid")
            a = tr.find("a", pred=lambda n: "discuss.php?d=" in (n.attrs.get("href") or ""))
            if a is None:
                continue
            subject = collapse(a.attrs.get("title")) or a.text()
            url = a.attrs.get("href")
            started_by = None
            started_at = None
            author_el = tr.find(pred=lambda n: "author" in n.classes and n.tag in ("td", "th"))
            if author_el is not None:
                info = author_el.find(cls_contains="author-info")
                if info is not None:
                    name_div = info.find("div")
                    if name_div is not None:
                        started_by = name_div.text()
                    t = info.find("time")
                    if t is not None:
                        started_at = from_unix(t.attrs.get("data-timestamp"))
            last_post_at = None
            last_el = tr.find(cls_contains="lastpost")
            if last_el is not None:
                t = last_el.find("time")
                if t is not None:
                    last_post_at = from_unix(t.attrs.get("data-timestamp"))
            replies = None
            rep_el = tr.find(pred=lambda n: any("replies" in c for c in n.classes))
            if rep_el is not None:
                m = re.search(r"\d+", rep_el.text())
                if m:
                    replies = int(m.group(0))
            discussions.append({
                "id": did,
                "subject": subject,
                "url": url,
                "started_by": started_by,
                "started_at": started_at,
                "last_post_at": last_post_at,
                "replies": replies,
            })
    return {"no_posts": no_posts, "count": len(discussions), "discussions": discussions}


def parse_grades_page(html_text: str) -> list:
    doc = parse_html(html_text)
    rows = []
    tables = doc.find_all("table")
    for tbl in tables:
        head_text = tbl.text()
        if "Course name" not in head_text and "Grade" not in head_text:
            continue
        for tr in tbl.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < 2:
                continue
            a = cells[0].find("a")
            course = (a.text() if a is not None else cells[0].text())
            if not course:
                continue
            href = a.attrs.get("href") if a is not None else ""
            m = re.search(r"[?&]id=(\d+)", href or "")
            grade = cells[1].text()
            rows.append({
                "course_id": int(m.group(1)) if m else None,
                "course": course,
                "grade": None if grade in ("", "-") else grade,
                "grade_raw": grade,
            })
        if rows:
            break
    return rows


def parse_login_error(html_text: str) -> str | None:
    m = re.search(r'id="loginerrormessage"[^>]*>(.*?)</div>', html_text, re.S)
    if not m:
        return None
    msg = collapse(re.sub(r"<[^>]+>", " ", m.group(1)))
    words = msg.split(" ")
    half = len(words) // 2
    if half and len(words) % 2 == 0 and words[:half] == words[half:]:
        msg = " ".join(words[:half])
    return msg or None


def _strip_html(fragment: str | None) -> str:
    """Turn a small HTML fragment (e.g. chat message) into plain text."""
    if not fragment:
        return ""
    return parse_html(fragment).readable_text().replace("\n", " ").strip()


def parse_folder_page(html_text: str, base: str = DEFAULT_BASE) -> dict:
    """Folder activity page -> list of files (filename + pluginfile URL)."""
    doc = parse_html(html_text)
    main = doc.find(id="region-main") or doc
    info = doc.find(attrs_equal={"data-region": "activity-information"})
    name = info.attrs.get("data-activityname") if info is not None else None
    if not name:
        h1 = doc.find("h1")
        name = h1.text() if h1 is not None else ""
    files = []
    seen = set()
    for a in main.find_all("a", pred=lambda n: "pluginfile.php" in (n.attrs.get("href") or "")):
        url = a.attrs.get("href")
        if url in seen:
            continue
        seen.add(url)
        files.append({"filename": a.text() or a.attrs.get("title") or "file", "url": url})
    zip_url = None
    for a in main.find_all("a"):
        h = a.attrs.get("href") or ""
        if "download_folder.php" in h or "/mod/folder/download" in h:
            zip_url = h
            break
    intro = doc.find(id="intro")
    return {"name": name, "files": files, "download_all_url": zip_url,
            "description_text": intro.readable_text()[:2000] if intro is not None else ""}


def parse_quiz_page(html_text: str, cmid: str, base: str = DEFAULT_BASE) -> dict:
    """Quiz landing page -> dates, attempts info, intro, attempt/review links."""
    doc = parse_html(html_text)
    info = doc.find(attrs_equal={"data-region": "activity-information"})
    name = info.attrs.get("data-activityname") if info is not None else None
    if not name:
        h1 = doc.find("h1")
        name = h1.text() if h1 is not None else ""
    dates = _flat_dates(parse_dates_block(info if info is not None else doc))
    qi = doc.find(cls_contains="quizinfo")
    info_lines = []
    if qi is not None:
        info_lines = [x for x in (collapse(l) for l in qi.readable_text().split("\n")) if x]
    main = doc.find(id="region-main") or doc
    intro = doc.find(id="intro")
    if intro is None:
        intro = doc.find(cls_contains="quizintro")
    attachments = []
    if intro is not None:
        for a in intro.find_all("a", pred=lambda n: "pluginfile.php" in (n.attrs.get("href") or "")):
            attachments.append({"filename": a.text() or "attachment", "url": a.attrs.get("href")})
    links = []
    seen = set()
    for a in main.find_all("a"):
        h = a.attrs.get("href") or ""
        if any(k in h for k in ("/mod/quiz/attempt.php", "/mod/quiz/review.php",
                                "/mod/quiz/summary.php", "/mod/quiz/startattempt.php")):
            if h not in seen:
                seen.add(h)
                links.append({"text": a.text()[:80], "url": h})
    attempts_allowed = None
    for line in info_lines:
        m = re.match(r"(?i)attempts allowed\s*:\s*(.+)$", line)
        if m:
            attempts_allowed = m.group(1).strip()
    # Free-text status lines around attempts / grades from the main region
    status_lines = []
    for line in (collapse(l) for l in main.readable_text().split("\n")):
        low = line.lower()
        if not line or len(line) > 220:
            continue
        if any(k in low for k in ("attempt", "grade", "marks", "time limit", "timeleft", "submitted", "not yet")):
            if line not in status_lines:
                status_lines.append(line)
    return {"ok": True, "cmid": str(cmid), "name": name,
            "url": f"{base}/mod/quiz/view.php?id={cmid}",
            "opened": dates.get("opened"), "closed": dates.get("closed") or dates.get("closes"),
            "dates": dates, "attempts_allowed": attempts_allowed, "info": info_lines,
            "status_lines": status_lines[:12], "attachments": attachments,
            "attempt_or_review_links": links,
            "description_text": intro.readable_text()[:2000] if intro is not None else ""}


# --------------------------------------------------------------------------
# Assignment submission form (editsubmission) parsing helpers
# --------------------------------------------------------------------------

def _collect_form_fields(form: Node) -> list:
    """Return [(name, value), ...] for all submittable fields of a form."""
    fields = []
    for i in form.find_all("input"):
        t = (i.attrs.get("type") or "text").lower()
        n = i.attrs.get("name")
        if not n or t in ("submit", "button", "reset", "image", "file"):
            continue
        if t in ("checkbox", "radio") and "checked" not in i.attrs:
            continue
        fields.append((n, i.attrs.get("value") or ""))
    for s in form.find_all("select"):
        n = s.attrs.get("name")
        if not n:
            continue
        opts = s.find_all("option")
        sel = [o for o in opts if "selected" in o.attrs] or opts[:1]
        for o in sel:
            val = o.attrs.get("value") if "value" in o.attrs else o.text()
            fields.append((n, val))
    for ta in form.find_all("textarea"):
        n = ta.attrs.get("name")
        if n:
            fields.append((n, ta.text(skip_classes=None)))
    return fields


def _form_submit_button(form: Node) -> tuple | None:
    for i in form.find_all("input", pred=lambda n: (n.attrs.get("type") or "").lower() == "submit"):
        n = i.attrs.get("name")
        if n:
            return n, i.attrs.get("value") or "Submit"
    for b in form.find_all("button"):
        t = (b.attrs.get("type") or "submit").lower()
        if t != "submit":
            continue
        n = b.attrs.get("name") or "submitbutton"
        return n, b.attrs.get("value") or b.text() or "Submit"
    return None


def parse_filemanager_options(html_text: str) -> dict:
    """Constraints of the filemanager widget embedded in the editsubmission page."""
    out = {"maxfiles": None, "maxbytes": None, "accepted_types": [], "context_id": None,
           "upload_repo_id": None, "client_id": None, "itemid": None}
    m = re.search(r'"itemid":(\d+)', html_text)
    if m:
        out["itemid"] = int(m.group(1))
    m = re.search(r'"maxfiles":"?(\d+)"?', html_text)
    if m:
        out["maxfiles"] = int(m.group(1))
    m = re.search(r'"maxbytes":"?(\d+)"?', html_text)
    if m:
        out["maxbytes"] = int(m.group(1))
    m = re.search(r'"accepted_types":(\[[^\]]*\])', html_text)
    if m:
        try:
            out["accepted_types"] = json.loads(m.group(1))
        except Exception:
            out["accepted_types"] = []
    m = re.search(r'"context":\{"id":(\d+)', html_text)
    if m:
        out["context_id"] = int(m.group(1))
    m = re.search(r'"(\d+)"\s*:\s*\{[^{}]*?"type"\s*:\s*"upload"', html_text)
    if m:
        out["upload_repo_id"] = int(m.group(1))
    m = re.search(r'"client_id":"([^"]+)"', html_text)
    if m:
        out["client_id"] = m.group(1)
    return out


def parse_draft_files(html_text: str, itemid) -> list:
    """Existing files in the filemanager draft area (from page init JSON)."""
    out = []
    try:
        m = re.search(r'"itemid":%s,\s*"list":(\[.*?\]),\s*"filecount"' % re.escape(str(itemid)),
                      html_text, re.S)
        if m:
            for f in json.loads(m.group(1)):
                out.append({"filename": f.get("filename"), "filepath": f.get("filepath", "/"),
                            "size": f.get("filesize") or f.get("size")})
    except Exception:
        pass
    return out


def parse_assign_edit_form(html_text: str, cmid: str, base: str = DEFAULT_BASE) -> dict | None:
    """Parse the editsubmission page -> the assignment submission form + filemanager info."""
    doc = parse_html(html_text)
    target = None
    for f in doc.find_all("form"):
        names = [(i.attrs.get("name") or "") for i in f.find_all("input")]
        if "files_filemanager" in names or "_qf__mod_assign_submission_form" in names:
            target = f
            break
    if target is None:
        return None
    fields = _collect_form_fields(target)
    fm_itemid = None
    for k, v in fields:
        if k == "files_filemanager":
            fm_itemid = v
    button = _form_submit_button(target)
    info = doc.find(attrs_equal={"data-region": "activity-information"})
    name = info.attrs.get("data-activityname") if info is not None else None
    fm = parse_filemanager_options(html_text)
    if fm_itemid:
        fm["itemid"] = int(fm_itemid) if str(fm_itemid).isdigit() else fm.get("itemid")
    existing = parse_draft_files(html_text, fm_itemid) if fm_itemid else []
    return {
        "action_url": target.attrs.get("action") or f"{base}/mod/assign/view.php",
        "fields": fields,
        "itemid": str(fm_itemid) if fm_itemid else None,
        "button": {"name": button[0], "value": button[1]} if button else None,
        "filemanager": fm,
        "existing_draft_files": existing,
        "name": name,
    }


def find_assign_confirm_form(html_text: str) -> dict | None:
    """Find the 'Submit assignment' (confirm draft) form on the assignment view page."""
    doc = parse_html(html_text)
    for f in doc.find_all("form"):
        fields = _collect_form_fields(f)
        action_vals = [v for k, v in fields if k == "action"]
        btn = _form_submit_button(f)
        btn_text = ((btn[1] if btn else "") or "").lower()
        if any(v.lower() == "submit" for v in action_vals) or "submit assignment" in btn_text:
            return {"action_url": f.attrs.get("action") or "", "fields": fields,
                    "button": {"name": btn[0], "value": btn[1]} if btn else None}
    return None


# --------------------------------------------------------------------------
# HTTP client
# --------------------------------------------------------------------------

class _Resp:
    __slots__ = ("status", "final_url", "headers", "body")

    def __init__(self, status, final_url, headers, body):
        self.status = status
        self.final_url = final_url
        self.headers = headers
        self.body = body


def _is_login_path(url: str) -> bool:
    try:
        path = urllib.parse.urlparse(url).path
    except Exception:
        return False
    return path.startswith("/login/")


class Lms:
    def __init__(self, base_url: str | None = None, session_file: str | None = None,
                 timeout: int = 30, username: str | None = None, password: str | None = None):
        self.base = (base_url or os.environ.get("LMS_BASE_URL") or DEFAULT_BASE).rstrip("/")
        self.host = urllib.parse.urlparse(self.base).netloc
        self.timeout = timeout
        self.username = username
        self.password = password
        self.session_file = session_file or os.environ.get("LMS_SESSION_FILE") or os.path.join(
            os.path.expanduser("~"), ".lms-iiitk", "session.json"
        )
        self.jar = http.cookiejar.CookieJar()
        self.sesskey = None
        self.userid = None
        self.name = None
        self.saved_at = None
        self._lock = threading.Lock()
        self._load_session()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    # ---- session persistence ----
    def _load_session(self):
        try:
            if not os.path.exists(self.session_file):
                return
            with open(self.session_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("base_url") != self.base:
                return
            for c in data.get("cookies") or []:
                try:
                    ck = http.cookiejar.Cookie(
                        version=0, name=c["name"], value=c["value"], port=None, port_specified=False,
                        domain=c.get("domain", self.host), domain_specified=True,
                        domain_initial_dot=c.get("domain", "").startswith("."),
                        path=c.get("path", "/"), path_specified=True,
                        secure=bool(c.get("secure")), expires=c.get("expires"), discard=False,
                        comment=None, comment_url=None, rest={}, rfc2109=False,
                    )
                    self.jar.set_cookie(ck)
                except Exception:
                    continue
            self.sesskey = data.get("sesskey")
            self.userid = data.get("userid")
            self.name = data.get("name")
            self.saved_at = data.get("saved_at")
        except Exception:
            pass

    def _save_session(self):
        try:
            d = os.path.dirname(self.session_file)
            if d:
                os.makedirs(d, mode=0o700, exist_ok=True)
            cookies = []
            for c in self.jar:
                cookies.append({
                    "name": c.name, "value": c.value, "domain": c.domain, "path": c.path,
                    "secure": bool(c.secure), "expires": c.expires,
                })
            self.saved_at = iso(now_ist())
            payload = {
                "base_url": self.base, "cookies": cookies, "sesskey": self.sesskey,
                "userid": self.userid, "name": self.name, "saved_at": self.saved_at,
            }
            tmp = self.session_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
            os.replace(tmp, self.session_file)
            try:
                os.chmod(self.session_file, 0o600)
            except Exception:
                pass
        except Exception:
            pass

    def logout(self):
        self.jar.clear()
        self.sesskey = None
        self.userid = None
        self.name = None
        try:
            if os.path.exists(self.session_file):
                os.remove(self.session_file)
        except Exception:
            pass

    def _has_cookie(self) -> bool:
        for c in self.jar:
            if c.name == "MoodleSession" and c.value:
                return True
        return False

    # ---- low level ----
    def url_for(self, target: str) -> str:
        t = (target or "").strip()
        if t.startswith("http://") or t.startswith("https://"):
            p = urllib.parse.urlparse(t)
            if p.netloc.lower() != self.host.lower():
                raise LmsError("external_url", f"Refusing to request a non-LMS URL: {t}")
            return t
        if not t.startswith("/"):
            t = "/" + t
        return self.base + t

    def _raw_request(self, method: str, url: str, data: bytes | None = None,
                     headers: dict | None = None) -> _Resp:
        hdrs = {"User-Agent": UA, "Accept": "*/*"}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                body = resp.read()
                return _Resp(resp.status, resp.geturl(), {k.lower(): v for k, v in resp.headers.items()}, body)
        except urllib.error.HTTPError as e:
            try:
                body = e.read()
            except Exception:
                body = b""
            hdrs_l = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
            return _Resp(e.code, e.geturl() or url, hdrs_l, body)
        except urllib.error.URLError as e:
            raise LmsError("network_error", f"Could not reach {url}: {getattr(e, 'reason', e)}")
        except (TimeoutError, OSError) as e:
            raise LmsError("network_error", f"Request failed for {url}: {e}")

    # ---- session handling ----
    def _apply_session(self, html_text: str):
        m = re.search(r'"sesskey":"([^"]+)"', html_text)
        if m:
            self.sesskey = m.group(1)
        m = (re.search(r'data-userid="(\d+)"', html_text)
             or re.search(r'/user/profile\.php\?id=(\d+)', html_text))
        if m:
            self.userid = m.group(1)
        m = re.search(r'class="userinitials[^"]*"[^>]*title="([^"]+)"', html_text)
        if m:
            self.name = htmlmod.unescape(m.group(1))

    def login(self):
        user = self.username or os.environ.get("LMS_USERNAME")
        pwd = self.password or os.environ.get("LMS_PASSWORD")
        if not user or not pwd:
            raise LmsError(
                "not_authenticated",
                "No valid LMS session and no credentials available. Set the LMS_USERNAME and "
                "LMS_PASSWORD environment variables (or pass --username/--password).",
            )
        self.jar.clear()
        self.sesskey = None
        self.userid = None
        self.name = None
        r = self._raw_request("GET", self.base + "/login/index.php")
        page = r.body.decode("utf-8", "replace")
        m = (re.search(r'<input[^>]*name="logintoken"[^>]*value="([^"]*)"', page)
             or re.search(r'<input[^>]*value="([^"]*)"[^>]*name="logintoken"', page))
        token = htmlmod.unescape(m.group(1)) if m else ""
        body = urllib.parse.urlencode({
            "username": user, "password": pwd, "logintoken": token, "anchor": "",
        }).encode("utf-8")
        r2 = self._raw_request(
            "POST", self.base + "/login/index.php", data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        page2 = r2.body.decode("utf-8", "replace")
        if _is_login_path(r2.final_url) or _is_login_path(urllib.parse.urlparse(r2.final_url).path or ""):
            msg = parse_login_error(page2) or "Login failed (invalid username or password)."
            raise LmsError("login_failed", msg)
        self._apply_session(page2)
        if not self.sesskey:
            r3 = self._raw_request("GET", self.base + "/my/")
            if _is_login_path(r3.final_url):
                raise LmsError("login_failed", "Login did not produce a session.")
            self._apply_session(r3.body.decode("utf-8", "replace"))
        if not self.sesskey:
            raise LmsError("login_failed", "Logged in but could not read a session key from Moodle.")
        self._save_session()
        return True

    def renew(self):
        r = self._raw_request("GET", self.base + "/my/")
        if not _is_login_path(r.final_url):
            self._apply_session(r.body.decode("utf-8", "replace"))
            if self.sesskey:
                self._save_session()
                return True
        self.login()
        return True

    def ensure_session(self):
        if self.sesskey and self._has_cookie():
            return
        self.renew()

    def request(self, target: str, method: str = "GET", data: bytes | None = None,
                headers: dict | None = None, _retry: bool = True) -> _Resp:
        url = self.url_for(target)
        self.ensure_session()
        r = self._raw_request(method, url, data=data, headers=headers)
        if _is_login_path(r.final_url):
            if _retry:
                self.login()
                return self.request(target, method, data, headers, _retry=False)
            raise LmsError("not_authenticated", "Session expired and re-login failed.")
        if r.status >= 400:
            raise LmsError("http_error", f"HTTP {r.status} for {urllib.parse.urlparse(url).path}",
                           {"status": r.status, "url": url})
        return r

    def get_text(self, target: str) -> str:
        return self.request(target).body.decode("utf-8", "replace")

    def ajax(self, methodname: str, args: dict | None = None, _retry: bool = True):
        self.ensure_session()
        url = f"{self.base}/lib/ajax/service.php?sesskey={urllib.parse.quote(self.sesskey or '', safe='')}"
        payload = json.dumps([{"index": 0, "methodname": methodname, "args": args or {}}]).encode("utf-8")
        r = self._raw_request("POST", url, data=payload, headers={"Content-Type": "application/json"})
        if _is_login_path(r.final_url):
            if _retry:
                self.login()
                return self.ajax(methodname, args, _retry=False)
            raise LmsError("not_authenticated", "Session expired and re-login failed.")
        txt = r.body.decode("utf-8", "replace")
        try:
            j = json.loads(txt)
        except Exception:
            if _retry:
                self.renew()
                return self.ajax(methodname, args, _retry=False)
            raise LmsError("bad_response", "Unexpected non-JSON response from the Moodle AJAX endpoint.",
                           {"status": r.status, "body": txt[:200]})
        item = j[0] if isinstance(j, list) and j else {}
        if isinstance(item, dict) and item.get("error"):
            exc = item.get("exception") or {}
            code = exc.get("errorcode") or "ajax_error"
            if _retry and code in ("sessionerror", "servicerequireslogin", "invalidtoken",
                                   "requireloginerror", "accessexception", "invalidrecord"):
                self.renew()
                return self.ajax(methodname, args, _retry=False)
            raise LmsError(code, exc.get("message") or f"Moodle AJAX error in {methodname}")
        return item.get("data") if isinstance(item, dict) else None

    # ---- shared data access ----
    def _all_courses(self) -> list:
        out = {}
        offset = 0
        now = now_ist()
        while True:
            data = self.ajax(
                "core_course_get_enrolled_courses_by_timeline_classification",
                {"classification": "all", "limit": 0, "offset": offset, "sort": "fullname"},
            ) or {}
            for c in data.get("courses") or []:
                cid = c.get("id")
                if cid is None:
                    continue
                start = int(c.get("startdate") or 0)
                end = int(c.get("enddate") or 0)
                start_dt = datetime.fromtimestamp(start, IST) if start else None
                end_dt = datetime.fromtimestamp(end, IST) if end else None
                # Current courses: no end date, or ended in the last 7 days
                # (grace period around semester rollover). Old semesters drop out.
                keep = (end == 0) or (end_dt is not None and end_dt >= now - timedelta(days=7))
                out[cid] = {
                    "id": cid,
                    "shortname": c.get("shortname"),
                    "fullname": c.get("fullname"),
                    "start_date": iso(start_dt),
                    "end_date": iso(end_dt),
                    "url": f"{self.base}/course/view.php?id={cid}",
                    "_start": start, "_end": end, "_keep": keep,
                }
            nxt = data.get("nextoffset") or 0
            if not nxt or nxt <= offset:
                break
            offset = nxt
        return list(out.values())

    def _course_public(self, c: dict) -> dict:
        now_ts = now_ist().timestamp()
        start, end = c["_start"], c["_end"]
        if end == 0 or (start <= now_ts <= end) or (start == 0 and end >= now_ts):
            status = "current"
        elif start > now_ts:
            status = "upcoming"
        else:
            status = "past"
        return {
            "id": c["id"], "shortname": c["shortname"], "fullname": c["fullname"],
            "start_date": c["start_date"], "end_date": c["end_date"],
            "status": status, "url": c["url"],
        }

    # ---- commands ----
    def cmd_whoami(self, args) -> dict:
        # Always touch /my/ so a stale cached session is detected and renewed.
        self.ensure_session()
        r = self.request("/my/")
        self._apply_session(r.body.decode("utf-8", "replace"))
        self._save_session()
        return {"ok": True, "userid": self.userid, "name": self.name, "base_url": self.base,
                "authenticated": True, "session_saved_at": self.saved_at, "cli_version": VERSION}

    def cmd_login(self, args) -> dict:
        self.login()
        return {"ok": True, "logged_in": True, "userid": self.userid, "name": self.name,
                "base_url": self.base, "session_file": self.session_file}

    def cmd_logout(self, args) -> dict:
        self.logout()
        return {"ok": True, "logged_out": True, "session_file": self.session_file}

    def cmd_courses(self, args) -> dict:
        classification = getattr(args, "classification", "all") or "all"
        if classification == "all":
            courses = self._all_courses()
        else:
            out = {}
            data = self.ajax(
                "core_course_get_enrolled_courses_by_timeline_classification",
                {"classification": classification, "limit": 0, "offset": 0, "sort": "fullname"},
            ) or {}
            for c in data.get("courses") or []:
                cid = c.get("id")
                s = int(c.get("startdate") or 0)
                e = int(c.get("enddate") or 0)
                out[cid] = {
                    "id": cid, "shortname": c.get("shortname"), "fullname": c.get("fullname"),
                    "start_date": iso(datetime.fromtimestamp(s, IST)) if s else None,
                    "end_date": iso(datetime.fromtimestamp(e, IST)) if e else None,
                    "url": f"{self.base}/course/view.php?id={cid}",
                    "_start": s, "_end": e, "_keep": True,
                }
            courses = list(out.values())
        pub = sorted((self._course_public(c) for c in courses), key=lambda x: (x["status"] != "current", x["fullname"] or ""))
        return {"ok": True, "count": len(pub),
                "current_count": sum(1 for c in pub if c["status"] == "current"),
                "courses": pub}

    def cmd_course(self, args) -> dict:
        html_text = self.get_text(f"/course/view.php?id={int(args.course_id)}")
        parsed = parse_course_page(html_text, self.base)
        return {"ok": True, "course_id": int(args.course_id), "name": parsed["name"],
                "url": f"{self.base}/course/view.php?id={int(args.course_id)}",
                "activity_count": len(parsed["activities"]), "sections": parsed["sections"]}

    def assignment(self, cmid) -> dict:
        cmid = _extract_cmid(cmid, "assign")
        html_text = self.get_text(f"/mod/assign/view.php?id={cmid}")
        return parse_assign_page(html_text, cmid, self.base)

    def cmd_assignment(self, args) -> dict:
        return self.assignment(args.cmid)

    def cmd_deadlines(self, args) -> dict:
        now = now_ist()
        now_ts = now.timestamp()
        if args.course:
            courses = [c for c in self._all_courses() if c["id"] == int(args.course)]
        else:
            courses = self._all_courses()
            if not args.all_courses:
                courses = [c for c in courses if c["_keep"]]

        def fetch(c):
            try:
                return c, parse_course_page(self.get_text(f"/course/view.php?id={c['id']}"), self.base), None
            except Exception as e:  # keep going with the other courses
                return c, None, str(e)

        items = []
        errors = []
        if courses:
            self.ensure_session()
            with ThreadPoolExecutor(max_workers=6) as ex:
                for c, parsed, err in ex.map(fetch, courses):
                    if parsed is None:
                        errors.append({"course_id": c["id"], "error": err})
                        continue
                    for a in parsed["activities"]:
                        if a["mod"] not in ("assign", "quiz"):
                            continue
                        d = a.get("dates") or {}
                        due_iso = d.get("due") or d.get("closes") or d.get("closed")
                        if not due_iso:
                            continue
                        try:
                            due_ts = datetime.fromisoformat(due_iso).timestamp()
                        except ValueError:
                            continue
                        if due_ts < now_ts - args.past_days * 86400 or due_ts > now_ts + args.days * 86400:
                            continue
                        items.append({
                            "cmid": a["cmid"], "mod": a["mod"], "course_id": c["id"],
                            "course": c["fullname"], "course_shortname": c["shortname"],
                            "name": a["name"], "opened": d.get("opened"), "due": due_iso,
                            "url": a["url"],
                        })
        items.sort(key=lambda x: x["due"])

        if not args.no_status and items:
            def f_status(item):
                if item["mod"] != "assign":
                    return item, None
                try:
                    return item, self.assignment(item["cmid"])
                except Exception as e:
                    return item, {"_error": str(e)}

            with ThreadPoolExecutor(max_workers=4) as ex:
                for item, a in ex.map(f_status, items):
                    if a is None:
                        item["state"] = "unknown"
                    elif "_error" in a:
                        item["state"] = "unknown"
                        item["status_error"] = a["_error"]
                    else:
                        item["state"] = a.get("state")
                        item["submission_status"] = (a.get("status") or {}).get("Submission status")
                        item["grading_status"] = a.get("grading_status")
                        item["time_remaining"] = a.get("time_remaining")
                        item["last_modified"] = a.get("last_modified")
                        item["can_add_submission"] = a.get("can_add_submission")
                        item["can_edit_submission"] = a.get("can_edit_submission")
                        item["attachment_count"] = len(a.get("attachments") or [])
        for it in items:
            due_ts = datetime.fromisoformat(it["due"]).timestamp()
            it["due_in_hours"] = round((due_ts - now_ts) / 3600.0, 2)
            it["is_overdue"] = due_ts < now_ts
            it["due_ist"] = datetime.fromisoformat(it["due"]).strftime("%a %d %b %Y, %I:%M %p IST")
        return {"ok": True, "generated_at": iso(now), "count": len(items),
                "window": {"days_ahead": args.days, "past_days": args.past_days},
                "courses_checked": len(courses), "errors": errors, "deadlines": items}

    def cmd_announcements(self, args) -> dict:
        courses = self._all_courses()
        if not args.all_courses:
            courses = [c for c in courses if c["_keep"]]

        def find_forums(c):
            try:
                parsed = parse_course_page(self.get_text(f"/course/view.php?id={c['id']}"), self.base)
                return c, parsed, None
            except Exception as e:
                return c, None, str(e)

        forum_jobs = []
        errors = []
        self.ensure_session()
        with ThreadPoolExecutor(max_workers=6) as ex:
            for c, parsed, err in ex.map(find_forums, courses):
                if parsed is None:
                    errors.append({"course_id": c["id"], "error": err})
                    continue
                forums = [a for a in parsed["activities"] if a["mod"] == "forum"
                          and "announce" in (a["name"] or "").lower()]
                if not forums:
                    forums = [a for a in parsed["activities"] if a["mod"] == "forum"][:1]
                for f in forums:
                    forum_jobs.append((c, f))

        def read_forum(job):
            c, f = job
            try:
                res = parse_forum_page(self.get_text(f"/mod/forum/view.php?id={f['cmid']}"), self.base)
                return c, f, res, None
            except Exception as e:
                return c, f, None, str(e)

        out = []
        if forum_jobs:
            with ThreadPoolExecutor(max_workers=6) as ex:
                for c, f, res, err in ex.map(read_forum, forum_jobs):
                    if res is None:
                        errors.append({"course_id": c["id"], "forum_cmid": f["cmid"], "error": err})
                        continue
                    if res["count"] == 0 and not args.verbose:
                        continue
                    out.append({
                        "course_id": c["id"], "course": c["fullname"], "course_shortname": c["shortname"],
                        "forum_cmid": f["cmid"], "forum_name": f["name"],
                        "forum_url": f["url"], "count": res["count"], "discussions": res["discussions"],
                    })
        out.sort(key=lambda x: (-(x["discussions"][0]["started_at"] or "") if x["discussions"] else ""))
        return {"ok": True, "checked_courses": len(courses), "forums_checked": len(forum_jobs),
                "with_posts": len(out), "errors": errors, "announcements": out}

    def cmd_grades(self, args) -> dict:
        html_text = self.get_text("/grade/report/overview/index.php")
        rows = parse_grades_page(html_text)
        return {"ok": True, "count": len(rows), "grades": rows,
                "note": "grade null means not published/available yet"}

    def cmd_calendar(self, args) -> dict:
        now = now_ist()
        if args.month:
            m = re.match(r"^(\d{4})-(\d{1,2})$", args.month.strip())
            if not m:
                raise LmsError("invalid_argument", "--month must look like YYYY-MM")
            year, month = int(m.group(1)), int(m.group(2))
        else:
            year, month = now.year, now.month
        data = self.ajax("core_calendar_get_calendar_monthly_view", {
            "year": year, "month": month, "courseid": int(args.course or 0), "day": 1,
            "view": "month", "includenavigation": False,
        }) or {}
        events = []
        for w in data.get("weeks") or []:
            for d in w.get("days") or []:
                for e in d.get("events") or []:
                    events.append({
                        "name": e.get("popupname") or e.get("name"),
                        "mod": e.get("modulename"),
                        "time": from_unix(e.get("timesort") or e.get("timestart")),
                        "url": e.get("url"),
                        "overdue": e.get("overdue"),
                        "event_type": e.get("eventtype"),
                    })
        events.sort(key=lambda x: x["time"] or "")
        return {"ok": True, "month": f"{year:04d}-{month:02d}", "count": len(events), "events": events}

    def cmd_notifications(self, args) -> dict:
        self.ensure_session()
        if not self.userid:
            self.renew()
        limit = max(1, min(int(args.limit or 20), 50))
        data = self.ajax("message_popup_get_popup_notifications", {
            "useridto": int(self.userid), "limit": limit, "offset": 0, "newestfirst": True,
        }) or {}
        items = []
        for n in data.get("notifications") or []:
            msg = n.get("fullmessage") or ""
            items.append({
                "id": n.get("id"),
                "subject": n.get("subject") or n.get("shortenedsubject"),
                "time": from_unix(n.get("timecreated")),
                "time_ago": n.get("timecreatedpretty"),
                "read": n.get("read"),
                "component": n.get("component"),
                "eventtype": n.get("eventtype"),
                "url": n.get("contexturl"),
                "message": collapse(msg)[:600],
            })
        return {"ok": True, "unread_count": data.get("unreadcount"), "count": len(items),
                "notifications": items}

    def cmd_ical_url(self, args) -> dict:
        allowed_what = {"all", "courses", "categories", "groups", "user"}
        allowed_period = {"recentupcoming", "weeknow", "monthnow", "monthnext"}
        what = args.what if args.what in allowed_what else "all"
        period = args.period if args.period in allowed_period else "recentupcoming"
        self.ensure_session()
        body = urllib.parse.urlencode({
            "sesskey": self.sesskey, "_qf__core_calendar_export_form": "1",
            "events[exportevents]": what, "period[timeperiod]": period,
            "generateurl": "Get calendar URL",
        }).encode("utf-8")
        r = self._raw_request(
            "POST", self.base + "/calendar/export.php", data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        page = r.body.decode("utf-8", "replace")
        url = None
        doc = parse_html(page)
        inp = doc.find(pred=lambda n: n.tag == "input" and (n.attrs.get("id") or "") == "calendarexporturl")
        if inp is not None:
            url = inp.attrs.get("value")
        if not url:
            m = re.search(r"https?://[^\"'\s<>]+export_execute\.php[^\"'\s<>]*", page)
            if m:
                url = htmlmod.unescape(m.group(0))
        if not url or "export_execute.php" not in url:
            raise LmsError("ical_unavailable", "Could not generate the calendar export URL from Moodle.")
        return {"ok": True, "url": url, "what": what, "period": period,
                "note": "The URL contains a per-user authtoken. Treat it as a secret (calendar read access)."}

    def cmd_read(self, args) -> dict:
        r = self.request(args.target)
        ct = (r.headers.get("content-type") or "").lower()
        if "html" not in ct and "xml" not in ct and "text/" not in ct:
            return {"ok": True, "url": r.final_url, "content_type": ct, "bytes": len(r.body),
                    "text": "", "note": "Non-HTML content. Use the download command for files."}
        page = r.body.decode("utf-8", "replace")
        doc = parse_html(page)
        t = doc.find("title")
        title = t.text() if t is not None else ""
        main = doc.find(id="region-main") or doc.find(pred=lambda n: n.tag == "body") or doc
        text = main.readable_text()
        truncated = len(text) > args.max_chars
        out = {"ok": True, "url": r.final_url, "title": title, "text": text[:args.max_chars],
               "text_length": len(text), "truncated": truncated}
        if args.links:
            links = []
            seen = set()
            for a in main.find_all("a"):
                href = (a.attrs.get("href") or "").strip()
                if not href or href.startswith("#") or href.lower().startswith("javascript:"):
                    continue
                absu = urllib.parse.urljoin(r.final_url, href)
                p = urllib.parse.urlparse(absu)
                if p.netloc.lower() != self.host.lower():
                    continue
                if absu in seen:
                    continue
                seen.add(absu)
                links.append({"text": a.text()[:100], "url": absu})
                if len(links) >= 80:
                    break
            out["links"] = links
        return out

    def download_to(self, target: str, out: str | None = None, dir: str | None = None,
                    force: bool = False, filename_hint: str | None = None) -> dict:
        r = self.request(target)
        ct = (r.headers.get("content-type") or "").lower()
        if "text/html" in ct and not force:
            raise LmsError("not_a_file",
                           "That URL returned an HTML page, not a file. Use `read` for pages.",
                           {"url": r.final_url})
        filename = None
        cd = r.headers.get("content-disposition") or ""
        m = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", cd, re.I)
        if m:
            filename = urllib.parse.unquote(m.group(1).strip().strip('"'))
        if not filename:
            m = re.search(r'filename\s*=\s*"([^"]+)"', cd, re.I) or re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
            if m:
                filename = m.group(1).strip().strip('"')
        if not filename and filename_hint:
            filename = filename_hint
        if not filename:
            p = urllib.parse.urlparse(r.final_url)
            filename = urllib.parse.unquote(os.path.basename(p.path)) or "download.bin"
        filename = re.sub(r'[\\/:*?"<>|\r\n]+', "_", filename).strip() or "download.bin"
        if out:
            path = out
        else:
            base_dir = dir or os.getcwd()
            path = os.path.join(base_dir, filename)
        d = os.path.dirname(os.path.abspath(path))
        if d:
            os.makedirs(d, exist_ok=True)
        if len(r.body) > MAX_DOWNLOAD_BYTES:
            raise LmsError("file_too_large", f"File is larger than {MAX_DOWNLOAD_BYTES} bytes.")
        with open(path, "wb") as fh:
            fh.write(r.body)
        return {"ok": True, "path": os.path.abspath(path), "filename": filename,
                "bytes": len(r.body), "content_type": ct, "url": r.final_url}

    def cmd_download(self, args) -> dict:
        return self.download_to(args.target, out=args.out, dir=args.dir, force=args.force)

    def cmd_materials(self, args) -> dict:
        """List (and optionally bulk-download) every resource / folder file in a course."""
        cid = int(args.course_id)
        parsed = parse_course_page(self.get_text(f"/course/view.php?id={cid}"), self.base)
        sec_of = {}
        for sec in parsed["sections"]:
            for a in sec["activities"]:
                sec_of[a["cmid"]] = sec["title"]
        materials = []
        for a in parsed["activities"]:
            if a["mod"] not in ("resource", "folder", "url"):
                continue
            item = {"cmid": a["cmid"], "mod": a["mod"], "section": sec_of.get(a["cmid"]),
                    "name": a["name"], "url": a["url"]}
            if a["mod"] == "folder":
                try:
                    fhtml = self.get_text(f"/mod/folder/view.php?id={a['cmid']}")
                    fp = parse_folder_page(fhtml, self.base)
                    item["files"] = fp["files"]
                    if fp.get("download_all_url"):
                        item["download_all_url"] = fp["download_all_url"]
                except Exception as e:
                    item["error"] = str(e)
            materials.append(item)
        out = {"ok": True, "course_id": cid, "course": parsed["name"],
               "resource_count": sum(1 for m in materials if m["mod"] == "resource"),
               "folder_count": sum(1 for m in materials if m["mod"] == "folder"),
               "url_count": sum(1 for m in materials if m["mod"] == "url"),
               "materials": materials}
        if args.download:
            saved, errors = [], []
            jobs = []
            for m in materials:
                if m["mod"] == "resource":
                    jobs.append((m["name"], m["url"]))
                elif m["mod"] == "folder":
                    for f in m.get("files") or []:
                        jobs.append((f["filename"], f["url"]))
            for name, url in jobs:
                try:
                    res = self.download_to(url, dir=args.download, filename_hint=name)
                    saved.append({"name": name, "path": res["path"], "bytes": res["bytes"],
                                  "content_type": res["content_type"]})
                except LmsError as e:
                    errors.append({"name": name, "url": url, "error": e.code, "message": e.message})
            out["download"] = {"dir": os.path.abspath(args.download), "saved_count": len(saved),
                               "error_count": len(errors), "files": saved, "errors": errors}
        return out

    def cmd_quiz(self, args) -> dict:
        cmid = _extract_cmid(args.cmid, "quiz")
        html_text = self.get_text(f"/mod/quiz/view.php?id={cmid}")
        return parse_quiz_page(html_text, cmid, self.base)

    def cmd_messages(self, args) -> dict:
        self.ensure_session()
        if not self.userid:
            self.renew()
        data = self.ajax("core_message_get_conversations", {"userid": int(self.userid)}) or {}
        type_names = {1: "individual", 2: "group", 3: "self"}
        per = max(1, min(int(args.limit or 3), 20))
        items = []
        for cv in data.get("conversations") or []:
            members = []
            for m in cv.get("members") or []:
                members.append({"id": m.get("id"), "name": m.get("fullname"),
                                "is_self": str(m.get("id")) == str(self.userid)})
            other = [m["name"] for m in members if not m["is_self"] and m["name"]]
            name = cv.get("name") or (", ".join(other) if other else "Conversation")
            msgs = []
            for m in (cv.get("messages") or [])[-per:]:
                msgs.append({"id": m.get("id"), "from": m.get("useridfrom"),
                             "from_self": str(m.get("useridfrom")) == str(self.userid),
                             "text": _strip_html(m.get("text")), "time": from_unix(m.get("timecreated"))})
            unread = (cv.get("isread") is False) or bool(cv.get("unreadcount"))
            if args.unread and not unread:
                continue
            items.append({
                "id": cv.get("id"), "name": name,
                "type": type_names.get(cv.get("type"), str(cv.get("type"))),
                "member_count": cv.get("membercount"), "members": members,
                "unread": bool(unread), "unread_count": cv.get("unreadcount"),
                "is_favourite": bool(cv.get("isfavourite")), "messages": msgs,
            })
        counts = {}
        try:
            counts = self.ajax("core_message_get_conversation_counts",
                               {"userid": int(self.userid)}) or {}
        except LmsError:
            pass
        return {"ok": True, "count": len(items), "conversation_counts": counts, "conversations": items,
                "note": "Message bodies are the last messages returned by Moodle for each conversation."}

    # ---- assignment submission (write action; only with --confirm) ----
    def _upload_draft_file(self, path: str, itemid: int, fm: dict) -> dict:
        url = f"{self.base}/repository/repository_ajax.php?action=upload"
        fname = os.path.basename(path)
        try:
            with open(path, "rb") as fh:
                content = fh.read()
        except OSError as e:
            raise LmsError("file_not_found", f"Cannot read file: {path} ({e})")
        fields = {
            "repo_id": str(fm.get("upload_repo_id") or 5),
            "p": "", "page": "", "env": "filemanager", "sesskey": self.sesskey or "",
            "client_id": fm.get("client_id") or ("lmscli" + str(int(time.time()))),
            "itemid": str(itemid), "maxbytes": str(fm.get("maxbytes") or -1),
            "areamaxbytes": "-1", "savepath": "/",
            "title": fname, "author": self.name or "", "license": "unknown",
        }
        if fm.get("context_id"):
            fields["ctx_id"] = str(fm["context_id"])
        boundary = "----lmsiiitk" + os.urandom(12).hex()
        lines = []
        for k, v in fields.items():
            lines.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
        ctype = "application/octet-stream"
        if fname.lower().endswith(".pdf"):
            ctype = "application/pdf"
        elif fname.lower().endswith((".txt", ".md", ".csv")):
            ctype = "text/plain"
        lines.append(
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"repo_upload_file\"; filename=\"{fname}\"\r\n"
             f"Content-Type: {ctype}\r\n\r\n").encode("utf-8") + content + b"\r\n")
        lines.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(lines)
        r = self._raw_request("POST", url, data=body,
                              headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        txt = r.body.decode("utf-8", "replace")
        try:
            j = json.loads(txt)
        except Exception:
            raise LmsError("upload_failed", "Unexpected response from the file upload endpoint.",
                           {"status": r.status, "body": txt[:300]})
        if isinstance(j, dict) and j.get("error"):
            raise LmsError("upload_failed", str(j.get("error"))[:300])
        if isinstance(j, dict) and j.get("event") == "fileexists":
            raise LmsError("upload_failed", "A file with that name already exists in the draft area.")
        return j if isinstance(j, dict) else {}

    def cmd_submit(self, args) -> dict:
        cmid = _extract_cmid(args.cmid, "assign")
        files = list(args.file or [])
        if not files:
            raise LmsError("invalid_argument", "Provide at least one file with --file <path> (repeatable).")
        for f in files:
            if not os.path.isfile(f):
                raise LmsError("file_not_found", f"File does not exist: {f}")
        edit_url = f"/mod/assign/view.php?id={cmid}&action=editsubmission"
        html_text = self.get_text(edit_url)
        form = parse_assign_edit_form(html_text, cmid, self.base)
        if form is None:
            raise LmsError("submission_locked",
                           "This assignment does not offer a file submission form right now "
                           "(closed, already submitted in a non-editable way, or no file submission).",
                           {"url": f"{self.base}/mod/assign/view.php?id={cmid}"})
        fm = form.get("filemanager") or {}
        existing = form.get("existing_draft_files") or []
        warnings = []
        maxfiles = fm.get("maxfiles")
        maxbytes = fm.get("maxbytes")
        accepted = [str(x).lower() for x in (fm.get("accepted_types") or [])]
        file_infos = []
        for f in files:
            size = os.path.getsize(f)
            fname = os.path.basename(f)
            file_infos.append({"path": os.path.abspath(f), "filename": fname, "bytes": size})
            if maxbytes and maxbytes > 0 and size > maxbytes:
                raise LmsError("file_too_large", f"{fname} is {size} bytes; Moodle allows {maxbytes} bytes.")
            if accepted and "*" not in accepted:
                if not any(fname.lower().endswith(e.lower()) for e in accepted if str(e).startswith(".")):
                    warnings.append(f"{fname} does not match accepted types {accepted} (Moodle may reject it)")
        keep_existing = bool(existing) and not args.replace
        total_after = len(files) + (len(existing) if keep_existing else 0)
        if maxfiles and maxfiles > 0 and total_after > maxfiles:
            raise LmsError("too_many_files",
                           f"Assignment allows {maxfiles} file(s); you are submitting {len(files)}"
                           + (f" and the draft area already holds {len(existing)} ({[x['filename'] for x in existing]}) -> use --replace"
                              if keep_existing else ""),
                           {"maxfiles": maxfiles, "draft_files": existing})
        a = self.assignment(cmid)
        if a.get("state") == "submitted" and not getattr(args, "resubmit", False):
            raise LmsError("already_submitted",
                           "This assignment is already submitted for grading. Re-run with --resubmit "
                           "to replace the submitted file(s).",
                           {"cmid": str(cmid), "state": "submitted", "url": a.get("url")})
        out = {"ok": True, "dry_run": not args.confirm, "cmid": str(cmid), "assignment": a.get("name"),
               "course": a.get("course"), "due": a.get("due"), "current_state": a.get("state"),
               "existing_draft_files": [x.get("filename") for x in existing],
               "replace_existing": bool(existing) and bool(args.replace),
               "files": file_infos, "constraints": {"maxfiles": maxfiles, "maxbytes": maxbytes,
                                                    "accepted_types": accepted},
               "warnings": warnings, "url": a.get("url")}
        if not args.confirm:
            out["plan"] = ([f"upload {len(files)} file(s) into Moodle draft area (itemid {fm.get('itemid')})"] +
                           ["save submission form (button '%s')" % (form.get("button") or {}).get("value", "Save")] +
                           ["if Moodle then shows a draft, confirm with the 'Submit assignment' form"])
            out["next_step"] = "Nothing was changed. Re-run the same command with --confirm to actually submit."
            return out
        # --confirm: actually do it
        use_itemid = int(fm.get("itemid") or 0)
        if (existing and args.replace) or (not existing and not fm.get("itemid")):
            # Fresh draft area: keeps any pre-existing draft files untouched (replace), or covers
            # a form that did not expose a draft itemid.
            use_itemid = 100000000 + int(time.time() * 1000) % 800000000
        for fi in file_infos:
            self._upload_draft_file(fi["path"], use_itemid, fm)
        post_fields = [(k, v) for k, v in form["fields"] if k not in ("files_filemanager",)]
        post_fields = [(k, v) for k, v in post_fields if k != "cancel"]
        post_fields.append(("files_filemanager", str(use_itemid)))
        btn = form.get("button") or {"name": "submitbutton", "value": "Save changes"}
        post_fields.append((btn["name"], btn["value"]))
        data = urllib.parse.urlencode(post_fields).encode("utf-8")
        r = self.request(form["action_url"], method="POST", data=data,
                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        page = r.body.decode("utf-8", "replace")
        state_parsed = parse_assign_page(page, str(cmid), self.base)
        state = state_parsed.get("state")
        submitted = state == "submitted"
        if not submitted and state == "draft":
            confirm = find_assign_confirm_form(page)
            if confirm is not None:
                cf = [(k, v) for k, v in confirm["fields"] if k != "cancel"]
                cbtn = confirm.get("button") or {"name": "submitbutton", "value": "Submit assignment"}
                cf.append((cbtn["name"], cbtn["value"]))
                r2 = self.request(confirm["action_url"] or form["action_url"], method="POST",
                                  data=urllib.parse.urlencode(cf).encode("utf-8"),
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
                state_parsed = parse_assign_page(r2.body.decode("utf-8", "replace"), str(cmid), self.base)
                state = state_parsed.get("state")
                submitted = state == "submitted"
        out.update({
            "dry_run": False,
            "state": state, "submitted": submitted,
            "submission_status": (state_parsed.get("status") or {}).get("Submission status"),
            "time_remaining": state_parsed.get("time_remaining"),
            "grading_status": state_parsed.get("grading_status"),
        })
        if not submitted:
            out["ok"] = False
            out["error"] = "submit_failed"
            out["message"] = ("Moodle saved the form but the assignment is not in 'submitted' state (state: %s). "
                              "Open the LMS link to finish." % state)
            out["url"] = f"{self.base}/mod/assign/view.php?id={cmid}"
        return out


def _extract_cmid(value, mod: str | None = None) -> str:
    s = str(value).strip()
    if s.isdigit():
        return s
    m = re.search(r"[?&]id=(\d+)", s)
    if m:
        return m.group(1)
    raise LmsError("invalid_argument", f"Not a valid activity id or URL: {value}")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lms-iiitk",
        description="CLI connector for the IIIT Kottayam UG LMS (Moodle). JSON output. Read-only except guarded `submit`.",
    )
    p.add_argument("--version", action="version", version="lms-iiitk " + VERSION)
    p.add_argument("--base-url", help="Moodle base URL (default: env LMS_BASE_URL or %s)" % DEFAULT_BASE)
    p.add_argument("--session-file", help="Session cache path (default: ~/.lms-iiitk/session.json)")
    p.add_argument("--timeout", type=int, default=30, help="HTTP timeout seconds (default 30)")
    p.add_argument("--username", help="LMS username (prefer env LMS_USERNAME)")
    p.add_argument("--password", help="LMS password (prefer env LMS_PASSWORD)")
    p.add_argument("--compact", action="store_true", help="Single-line JSON output")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("whoami", help="Show the logged-in LMS user")
    sub.add_parser("login", help="Force a fresh login and save the session")
    sub.add_parser("logout", help="Delete the cached session")

    sp = sub.add_parser("courses", help="List enrolled courses")
    sp.add_argument("--classification", default="all", choices=["all", "inprogress", "future", "past"])

    sp = sub.add_parser("course", help="Course sections and activities")
    sp.add_argument("course_id", type=int)

    sp = sub.add_parser("deadlines", help="Upcoming/overdue assignments and quizzes with submission status")
    sp.add_argument("--days", type=int, default=60, help="Look ahead N days (default 60)")
    sp.add_argument("--past-days", type=int, default=7, help="Include items due up to N days ago (default 7)")
    sp.add_argument("--course", type=int, help="Only this course id")
    sp.add_argument("--all-courses", action="store_true", help="Include old semester courses too")
    sp.add_argument("--no-status", action="store_true", help="Skip fetching submission status per assignment")

    sp = sub.add_parser("assignment", help="Assignment details: dates, status, attachments")
    sp.add_argument("cmid", help="Course-module id or full /mod/assign/view.php?id=... URL")

    sp = sub.add_parser("download", help="Download a file (attachment, resource, submission)")
    sp.add_argument("target", help="URL or path on the LMS (pluginfile.php/..., /mod/resource/view.php?id=...)")
    sp.add_argument("--out", help="Exact output file path")
    sp.add_argument("--dir", help="Directory to save into (default: current directory)")
    sp.add_argument("--force", action="store_true", help="Also save when the response is HTML")

    sp = sub.add_parser("announcements", help="Forum announcements with posts")
    sp.add_argument("--all-courses", action="store_true", help="Include old semester courses")
    sp.add_argument("--verbose", action="store_true", help="Include forums with zero posts")

    sub.add_parser("grades", help="Grade overview across courses")

    sp = sub.add_parser("calendar", help="Calendar events for a month")
    sp.add_argument("--month", help="YYYY-MM (default: current month)")
    sp.add_argument("--course", type=int, default=0, help="Course id (default: all)")

    sp = sub.add_parser("notifications", help="Recent Moodle notifications (submissions, grading, forum posts)")
    sp.add_argument("--limit", type=int, default=20, help="How many (1-50, default 20)")

    sp = sub.add_parser("ical-url", help="Generate the Moodle iCal subscription URL (secret token inside)")
    sp.add_argument("--what", default="all", help="all|courses|categories|groups|user")
    sp.add_argument("--period", default="recentupcoming", help="recentupcoming|weeknow|monthnow|monthnext")

    sp = sub.add_parser("read", help="Fetch any LMS page and return its readable text (+ optional links)")
    sp.add_argument("target", help="Path or full LMS URL")
    sp.add_argument("--max-chars", type=int, default=8000)
    sp.add_argument("--links", action="store_true", help="Also list links on the page")

    sp = sub.add_parser("materials", help="Every resource/folder file in a course (optional bulk download)")
    sp.add_argument("course_id", type=int)
    sp.add_argument("--download", metavar="DIR", help="Download all resource and folder files into DIR")

    sp = sub.add_parser("quiz", help="Quiz info: window, attempts allowed, intro, attempt/review links")
    sp.add_argument("cmid", help="Course-module id or /mod/quiz/view.php?id=... URL")

    sp = sub.add_parser("messages", help="Moodle message conversations with latest messages")
    sp.add_argument("--limit", type=int, default=3, help="Messages per conversation (default 3, max 20)")
    sp.add_argument("--unread", action="store_true", help="Only unread conversations")

    sp = sub.add_parser("submit", help="Upload file(s) to an assignment. DRY-RUN by default; add --confirm to really submit")
    sp.add_argument("cmid", help="Course-module id or /mod/assign/view.php?id=... URL")
    sp.add_argument("--file", action="append", required=True, help="File to submit (repeatable)")
    sp.add_argument("--replace", action="store_true",
                    help="Replace any existing draft files in the editor with --file")
    sp.add_argument("--resubmit", action="store_true",
                    help="Allow replacing files of an already-submitted assignment")
    sp.add_argument("--confirm", action="store_true", help="Actually upload and save/submit on the LMS")

    return p


def run_command(args) -> dict:
    client = Lms(
        base_url=args.base_url, session_file=args.session_file, timeout=args.timeout,
        username=args.username, password=args.password,
    )
    cmd = args.command
    table = {
        "whoami": client.cmd_whoami,
        "login": client.cmd_login,
        "logout": client.cmd_logout,
        "courses": client.cmd_courses,
        "course": client.cmd_course,
        "deadlines": client.cmd_deadlines,
        "assignment": client.cmd_assignment,
        "download": client.cmd_download,
        "announcements": client.cmd_announcements,
        "grades": client.cmd_grades,
        "calendar": client.cmd_calendar,
        "notifications": client.cmd_notifications,
        "ical-url": client.cmd_ical_url,
        "read": client.cmd_read,
        "materials": client.cmd_materials,
        "quiz": client.cmd_quiz,
        "messages": client.cmd_messages,
        "submit": client.cmd_submit,
    }
    fn = table.get(cmd)
    if fn is None:
        raise LmsError("unknown_command", f"Unknown command: {cmd}")
    return fn(args)


def emit(obj: dict, compact: bool = False):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if compact:
        print(json.dumps(obj, ensure_ascii=False))
    else:
        print(json.dumps(obj, ensure_ascii=False, indent=2))


def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    compact_flag = "--compact" in raw
    if compact_flag:  # allow --compact before or after the sub-command
        raw = [a for a in raw if a != "--compact"]
    parser = build_parser()
    args = parser.parse_args(raw)
    if compact_flag:
        args.compact = True
    try:
        result = run_command(args)
        emit(result, args.compact)
        return 0 if not (isinstance(result, dict) and result.get("ok") is False) else 1
    except LmsError as e:
        print(json.dumps(e.to_dict(), ensure_ascii=False))
        return 1
    except KeyboardInterrupt:
        return 130
    except Exception as e:  # last resort: still JSON
        if os.environ.get("LMS_DEBUG"):
            import traceback
            traceback.print_exc(file=sys.stderr)
        print(json.dumps({"ok": False, "error": "unexpected_error", "message": f"{type(e).__name__}: {e}"},
                         ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
