# MadHat Outreach

An end-to-end outbound pipeline for a one-person web studio: it finds local businesses on Google Maps,
pulls their email from their own website (or PagineGialle), and prepares personalised Gmail drafts, without
ever contacting the same business twice.

It replaced about 5 hours a week of manual prospecting and a pay-per-contact tool (Outscraper),
and runs at zero cost on a Windows PC plus a small Google Apps Script.

Built with an AI coding agent (Claude Code): I designed the system and made the decisions,
the agent wrote most of the code, and every step was tested against real data.
Started from [Zubdata/Google-Maps-Scraper](https://github.com/Zubdata/Google-Maps-Scraper) (GPL v3, see `LICENSE`).

Everything is in one script, `madhat_outreach.py`: a terminal menu for manual work and a `prepara`
command for the scheduled daily run.

## How it works

```
liste/ (cities x categories)            output/outreach.db (SQLite)
          |                                      ^   |
          v                                      |   v
  search queue --> Google Maps --> websites --> leads --> Gmail drafts --> Apps Script sends
  (4/day when     (cards only,    (25 in        (dedup,    (120/day,        (daily, also with
   leads run low)  fast)           parallel)     rules)     reply check)     the PC off)
```

- **Search queue.** Every city in `liste/citta.txt` x every category in `liste/categorie.txt`, worked through
  city by city. A search that was cut short (Chrome crashed, page did not load) stays in the queue and is
  retried on another day, up to 3 attempts. A captcha stops the searches for that run.
- **Collect first, extract later.** Maps searches only save the business cards; a separate step opens
  all pending websites in parallel. The daily routine searches only while fewer than 10 days of leads are ready.
- **Email extraction.** Homepage, then up to 3 contact pages; handles `mailto:`, HTML entities,
  Facebook's escaped addresses and Cloudflare-obfuscated addresses; drops junk and PEC (certified)
  mailboxes; checks the domain has an MX record. No email on the site: PagineGialle is tried.
- **Two offers.** Businesses with a real website get the redesign email (sites without HTTPS, a mobile
  viewport or a recent copyright year first); businesses with no site, or only social pages, get the
  new-website email.
- **One rule for who gets mailed.** Anyone we ever wrote to, on any subject, is never mailed again,
  and neither is anyone who replied. One business per email domain (shared providers like gmail.com are
  matched by address).
- **Replies without reading mail.** Each draft's Gmail thread ID is stored; any inbox message in one of
  those threads marks the business as replied. Only the `gmail.metadata` and `gmail.compose` scopes are used.
- **First run imports history.** Every recipient already in Drafts and Sent is recorded, so past
  outreach and personal contacts are never pitched.

## Daily operation

| Time | Where | What |
|---|---|---|
| 09:00 | Google Apps Script | sends the queued drafts (works with the PC off) |
| 10:00 | Windows Task Scheduler | `prepara`: searches if needed, extracts emails, prepares up to 120 new drafts, exports `output/contatti.xlsx` |

Everything is logged to `output/automatico.log`. If Chrome does not start, the routine still extracts
and prepares the drafts.

`output/` (gitignored): `outreach.db` is the archive of every business and every email sent,
`contatti.xlsx` its export, `vecchi_export/` older result files that can be imported with menu option 3.

## Setup (Windows)

Needs Python 3.15 and Google Chrome. From the project folder:

```
py -3.15 -m venv venv
venv\Scripts\pip install -r requirements.txt
venv\Scripts\python madhat_outreach.py
```

or double-click `Avvia MadHat Outreach.bat`.

Gmail: put an OAuth "Desktop app" client from Google Cloud Console (Gmail API enabled) in
`client_secret.json`. The first run from the menu opens the browser to log in; the token is saved in
`token.json`. If the login expires, the scheduled run logs it: start the menu once to log in again.
Both files, and everything in `output/`, are gitignored.

Scheduled task: `venv\Scripts\pythonw.exe madhat_outreach.py prepara`, started in the project folder.

## Usage

The menu (no arguments):

- `1` collect cards from Google Maps: from the queue (as many searches as you ask, e.g. 1000) or one
  search you type. If Chrome crashes it is reopened and the next search starts; stop with **Ctrl+C**
  (cards already read stay saved), not by closing Chrome.
- `2` extract the emails of all collected cards
- `3` import a CSV/Excel file of businesses and extract their emails
- `4` create Gmail drafts (how many, and which offer)
- `5` export everything to `output/contatti.xlsx`
- `6` run the daily routine now

Commands: `madhat_outreach.py prepara | raccogli | estrai | bozze | excel`.

## Configuration

At the top of `madhat_outreach.py`: daily limits and pauses (`DAILY_DRAFTS`, `SEARCHES_PER_DAY`,
`STOCK_DAYS`, ...) and the email texts (`SUBJECT_SITO`, `BODY_SITO`, `SUBJECT_SENZA_SITO`, `BODY_SENZA_SITO`).
Cities and categories: one per line in `liste/citta.txt` and `liste/categorie.txt`.

## Tests

```
venv\Scripts\python test_madhat_outreach.py
```

Fake Chrome, temporary folder, no Gmail: a crashed browser leaves the search to redo, the daily routine
still prepares drafts when Chrome fails, manual searches survive a Chrome crash and stop cleanly on a
captcha or Ctrl+C, and an error in the menu does not close the program.
