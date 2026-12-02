# Ledgerline renewals

A local web app for CS-2, renewal preparation. It builds a brief for every account renewing in the next 120 days from the data room, so an account manager only makes decisions. It shows problems, not facts: unpaid invoices, payments that may have arrived, contacts who left, low ratings, open tickets, and customers who are cancelling, threatening legal action or reporting a data leak.

The app treats 31 October 2026, the data room's as-of date, as today.

## Install

```bash
cd renewals
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run

```bash
.venv/bin/python app.py
```

Open http://localhost:8004. The first run creates `renewals.db` and loads the CSVs from `../ledgerline-data-room`, which it only reads. Delete `renewals.db` to start again.

| Environment variable | What it does | Default |
|---|---|---|
| `ANTHROPIC_API_KEY` | Lets the AI ticket reader call the Anthropic API | not set: the app uses precomputed results and the backstops |
| `ANTHROPIC_MODEL` | Model the ticket reader uses | `claude-opus-5-5` |
| `LEDGERLINE_DB` | SQLite file | `renewals/renewals.db` |
| `SECRET_KEY` | Signs the session that remembers the chosen person | a fixed local demo value |

The only network call the app makes is to the Anthropic API, and only when a key is set.

## AI ticket reader

The reader asks one question per support ticket: is the customer cancelling, threatening legal action, or reporting a data leak? It answers with a flag and the one sentence that supports it. Requester names and email addresses are removed before sending. A quote that is not an exact part of the ticket is treated as no flag and logged. A failed call is retried once, then the ticket is marked "not read" and Settings shows the count. The model never produces a number.

In the app, it reads only tickets of accounts in the renewal window, in the background, once per ticket. To precompute results for all 1,041 tickets so the demo runs without a key:

```bash
ANTHROPIC_API_KEY=... .venv/bin/python ai_reader.py precompute
```

This writes `ai_results.json`, which you commit; the app loads it on start. `.venv/bin/python ai_reader.py report` prints how many of the 7 known cases it caught and every other flag, which are false alarms until a person confirms them.

With AI off, or with no results, the phrase list, the open-ticket check and the low-rating check still run.

## Tests

```bash
.venv/bin/python -m unittest discover tests
```

The test of precomputed results is skipped until `ai_results.json` exists.

## 5-minute walkthrough

1. **Choose Nadia Sinclair.** The queue starts on her accounts. Quill & Corbin LLP is first under Act today with a red bar: a *Customer cancelling* warning that matched "notice of termination" and "terminating" in T880035 (5 Jul), the customer's sentence, and "Renewal terms were already sent." Everything else on the brief is one line: invoices, contacts and tickets have no issues.
2. **Click Not relevant.** The warning goes and the account leaves Act today. Open *All tickets*: T880035 shows "Dismissed by Nadia Sinclair, 31 Oct · Undo". Click Undo to bring it back.
3. **Set the filter to All.** Moreau Legal shows a legal threat (T880818); dismiss it and the open-ticket check still lists it as open 22 business days. Nair Strategy shows a data leak (T880701).
4. **Open Castellano, Crane & Co.** "Payment may have arrived": invoice INV-25845 is overdue, but a bank payment citing it arrived on 30 Oct. It says to wait for Marcus Bell. Switch person to Marcus Bell, open the same account and click Confirm payment.
5. **Open Glover Strategy.** An Enterprise account with an unpaid invoice and 20% seat use, so it is in Act today. The brief says no matching payment was found and to check with finance, and asks for a call before sending terms. Click Draft email: the email asks to book a call, and says the invoice is issued on the renewal date. Hand to finance has editable fields and a Copy button. Nothing is sent from the app.
6. **Log minutes** on any brief, then open **Weekly**: prep hours against the 4-hour target, rescue hours apart, and per-person minutes and "Not relevant" counts.
7. **Switch to Lucia Bell and open Settings.** Switch the AI off and on, change thresholds, add or remove phrases, and download the rules file for the Google Sheet. Upload a copy of `customers.csv` with the `renewal_date` header renamed: the app asks which column it is, saves the mapping and loads the file. Upload `payments.csv` with *Export as of* set to 26 Oct: every brief shows the amber "don't chase" banner.

## Notes on the data

- Account managers are filtered by employee ID, because Nadia Sinclair and Nadia Upton share a first name.
- Starting statuses come from the open HubSpot renewal deal. Accounts renewing in February have no deal yet and start at Not started.
- Every current contract is at list price, so no account shows the price-change line today.
- The two known false alarms, T880080 (Hollis & Petrov LLP) and T880825 (Clearwater Consulting Group), belong to accounts that renew outside the 120-day window, so they don't appear in the queue.
- Haddad Strategy (T881000) has no phrase-list match, so it needs the AI reader.
