# Prompt for Muse

Copy everything inside the block into your Muse desktop app (one message). Muse will read the
repo, install the CLI on its VM, ask you for your LMS username + password in a secure prompt,
test every command, and save the integration as a skill.

---

Build a custom connector + skill for my college LMS (IIIT Kottayam Moodle at
https://lmsug24.iiitkottayam.ac.in).

There is a ready read-only CLI for it: https://github.com/Asterisk-Hunter/lms-iiitk
Read README.md and CONNECTOR.md from that repo first. CONNECTOR.md is the spec: install
lms.py on your VM (Python 3.9+, standard library only, no pip deps), wrap the 12 commands as
connector tools with the names/descriptions in section 4, and save the skill described in
section 6 as "iiitk-lms".

Credentials: ask me for my LMS username and password through your secure credential prompt
and store them as LMS_USERNAME and LMS_PASSWORD. Do not ask me to paste them in chat, and never
print them.

Then run the verification checklist in section 7 against my live account and show me the
results (deadlines, courses, a test download).

Everything is read-only — do not attempt to submit, edit, or delete anything on the LMS.

After the connector works, create these recurring tasks:
1. Every day at 8:00 AM IST: check my deadlines for the next 14 days and tell me what is due
   in the next 24h / 72h / this week, what is still not submitted, and anything new in
   announcements or notifications. Keep it short.
2. Every day at 9:00 PM IST: same check, focused on what is still pending for tomorrow/this week.
For every pending deadline, also create a one-time reminder 24 hours before its due time.

---

## After it's set up, useful things to say to Muse

- "What do I have due this week?"
- "Anything new on the LMS? Did anything get graded?"
- "Open my CSS321 Lab-2, read the PDF and draft the R code for it."
- "Summarize the Module-1 slides for Data Warehousing and Data Mining."
- "What's the submission status of everything due in the next 14 days?"
- "Show my grades."

## If Muse asks during setup

- **"How do I install it?"** → point it to CONNECTOR.md section 1 (single-file curl install).
- **"Where do I put the credentials?"** → its secure credential prompt / credential store,
  names `LMS_USERNAME` and `LMS_PASSWORD`, exposed as environment variables.
- **"What should I classify the tools as?"** → all **Read** (read-only). No writes exist.
- **"The login failed."** → check you typed the same username/password you use at
  https://lmsug24.iiitkottayam.ac.in/login/index.php (case-sensitive password).

## Notes / caveats

- The LMS has no official API, so the CLI logs in as a web session (cookie cache
  `~/.lms-iiitk/session.json` on Muse's VM) and re-logs in automatically with the stored
  credentials when Moodle's ~8h session expires.
- The iCal URL command returns a secret token URL — only use it if you want to subscribe your
  calendar app; don't paste it in chats.
- If the college changes the LMS theme/version, a parser could break — tell Muse to re-check
  the repo for updates, or ping me.
