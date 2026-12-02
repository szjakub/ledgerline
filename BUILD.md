# Build plan: Ledgerline renewal preparation app

## Context

Ledgerline is a fictional company created for the Scaleworks AI Operator Challenge. Treat 31 October 2026 as today and use only the data room files in ../ledgerline-data-room, which are read-only. The data is messy on purpose.

The app supports CS-2, renewal preparation. Today account managers prepare each renewal from memory, and unpaid invoices and complaints surface on the renewal call. The app builds each renewal's brief automatically, and the account manager only makes decisions.

Design principle: show problems, not facts. An account manager should understand an account in five seconds. Anything that's fine takes one line or nothing. Keep the app simple, and don't add features beyond this plan.

Visual reference: design.html in this folder. Open it in a browser and match its layout, wording and interactions. Its data is sample data. The app computes everything from the data room.

Out of scope for this build: real sign-in and hosting. The app runs locally for the demo.

## Stack

- Python with Flask. Every page is server-rendered Jinja2 HTML.
- No frontend framework and no JavaScript library.
- Interactions use plain HTML:
  - each button is a small form that posts and returns to the same page;
  - the account manager filter is a link or GET form with a query parameter;
  - expanders and the Draft email, Hand to finance and Log minutes panels are `<details>` elements.
- Plain JavaScript only for the Copy buttons and for keeping the scroll position after a form post. Keep it to a few short functions.
- Plain CSS.
- SQLite.
- Runs locally with one command after installing requirements. No hosting or deployment config.
- Environment variables: Anthropic API key, model name, SQLite file path, and a secret key for the session that remembers the chosen person.
- The only external call is the Anthropic API. Make no other network calls: no CDNs, web fonts or analytics.
- A README covering install, run, and a 5-minute walkthrough.
- Commit as you go.

## Choosing a person (no passwords)

- The app opens on a "Choose who you are" screen listing each person with their role and what they can do. Clicking a name opens the app as that person.
- The header shows the current person and role, with a "Switch person" link back to the choice screen.
- People: the account managers from the data, Lucia Bell (rule owner) and Marcus Bell (finance).
- Roles:
  - **Account manager:** queue, briefs, Log minutes.
  - **Rule owner:** everything above, plus Settings.
  - **Finance:** everything above, plus the hold Confirm button.
- When an account manager is chosen, the queue filter starts on their own accounts. Otherwise it starts on All.
- Every logged action records the chosen person.
- Filter account managers by their ID, not first name, because two account managers are called Nadia.

## Data

- Load the data room CSVs: customers, contacts, contracts, invoices, payments, AR aging, opportunities, support tickets, NPS responses and monthly usage. The join keys are in the data room README.
- Use one loader function per source, so a live API can replace it later.
- Store an as-of date for each source.
- Settings has an upload screen for new exports:
  - Validate each upload's columns.
  - If a column is renamed, let the rule owner map it from a dropdown, and save the mapping.
  - A failed upload never replaces data.

## Rules

Store every threshold in the database and make it editable in Settings. Defaults:

- **Renewal window:** 120 days.
- **Checkpoints:** brief reviewed by 90 days before renewal, offer agreed by 60, terms sent by 45.
- **Usage risk:** seat use under 40%, or down 15 points or more over 3 months.
- **Open ticket:** open or pending for more than 5 business days.
- **Low rating:** a CSAT of 2 or lower.
- **Phrase list:** each phrase has a type: customer cancelling, legal threat, or data leak. Seed:
  - customer cancelling: "notice of termination", "terminating", "do not renew";
  - legal threat: "letter before action", "counsel", "solicitor", "legal action";
  - data leak: "data protection".

  Matching is case-insensitive, on ticket subject and body.
- **Act today:**
  - an active AI warning or phrase match;
  - an Enterprise account that is both unpaid and at usage risk;
  - a renewal due within 14 days with usage risk.
- **Billing contact left:** the contact's status starts with "left".
- **Stale NPS:** older than 12 months.
- **Data age:** any source more than 3 days old.
- **Offer:** renewing on current terms is the proposal. The smaller renewal right-sizes to the seats in use, never below the plan minimum, and offers Core when no Growth features are used. Read plan minimums, prices and features from the pricing document.
- **Price change:** if the account's current price per seat differs from the list price, flag it on the brief.
- **Larger account:** any Enterprise account.

## Renewal status

- Each brief has a status control: Not started, Brief reviewed, Offer agreed, Terms sent, Renewed, Lost.
- The starting status comes from the renewal deal stage in the opportunities file. After that, account managers change it, and each change records the person and date.
- An account below the status its checkpoint requires goes into "Behind schedule: catch up by 13 Nov".
- Renewed and Lost accounts move to "Done".

## Payment hold

- **Match:** for each overdue invoice, look for an unmatched receipt with the invoice number in its memo, or with the same amount (within $0.01) and a payer name containing the first word of the customer name. A receipt whose memo cites any invoice number matches only by memo.
- **Hold shown:** "Payment may have arrived", with the invoice and receipt. The invoice can't be chased.
- **Clearing:** a hold clears only when Marcus clicks Confirm, or when a payments upload newer than the hold shows the payment applied. Never clear it from older data.
- **No match:** the brief says "No matching payment found. Bank payments can take 3 to 5 working days to post. Check with finance before chasing."

## AI ticket reader

- **Scope:** reads only support tickets, for accounts in the renewal window. When an account enters the window, read its past tickets too. Each ticket is read once and the result stored by ticket ID.
- **Redaction:** remove requester names and email addresses, and strip email addresses from the body, before sending.
- **One question:** is the customer cancelling, threatening legal action, or reporting a data leak? Call the Anthropic API, with the model name from an environment variable (check current names in Anthropic's docs). Ask for JSON only:
  - `flag`: `leaving`, `legal_threat`, `data_leak` or `none`;
  - `quote`: the single sentence that supports it.
- **Quote check:** the quote must be an exact substring of the ticket. If not, treat the result as `none` and log it.
- **Failures:** retry once. If it fails again, mark the ticket "not read", keep the backstops running, and show the unread count in Settings.
- **Offline demo:** provide one command to precompute results for all tickets. Commit the results, so the app runs without an API key.
- **Switch:** AI on/off in Settings. When it's off, the backstops still run: open tickets, low ratings and the phrase list.
- The model never produces a number. Code computes everything else.

## Screens

### Choose who you are

A list of people, each with name, role and one line on what they can do. Clicking a name opens the Renewals screen as that person.

### Queue (left)

- One filter: account manager (or All).
- Groups, in order, each sorted by days to renewal:
  - Act today
  - Behind schedule: catch up by 13 Nov
  - On schedule
  - Done
- Each row has two lines: the account name, then ARR, renewal date and one reason.
- Reasons:

  | Situation | Reason shown |
  |---|---|
  | Cancellation warning | Customer cancelling |
  | Legal warning | Legal threat |
  | Data warning | Data leak |
  | Renews soon with low usage | Renews in 4 days, low usage |
  | Enterprise, unpaid, low usage | Unpaid invoice, low usage |
  | Hold | Payment may have arrived |
  | Unpaid invoice | Unpaid invoice |
  | Low-rated ticket | Low ticket rating |
  | Open ticket | Ticket open 14 business days |
  | Low usage only | Low usage, 21% of seats |
  | Nothing wrong | The next checkpoint: "Review brief by 5 Nov", "Agree offer by…" or "Send terms by…" |

- Accounts with an AI or phrase warning get a thin red bar on the left of the row, and their reason is shown in red. No other reason is red.

### Brief (right)

- **Header:** account, plan, seats, renewal date and days left, with "Data as of 31 Oct" in small text.
- **Status control:** with "Set by [name], [date]".
- **Amber banner:** only when data is stale. It says not to chase payments until a newer export is uploaded.
- **Three tiles:** ARR; seat use as a percentage with "24 of 25 seats", shown in amber below 40%; NPS with its date, marked "stale" when old.
- **Warnings:** a thin red left border.
  - The label shows the type, the matched phrases, the ticket ID and the date, for example: Customer cancelling · matched "terminating" · T880035 · 5 Jul.
  - Then the customer's exact sentence, with matched phrases highlighted.
  - "Renewal terms were already sent." when the status is Terms sent or later.
  - One "Not relevant" button.
  - A "Details" expander holds the ticket's tag and status, and what found it (AI, the phrase list, or both).
- **Problems only:** each line starts with a short label instead of a symbol:
  - "Payment may have arrived" (hold), with Confirm for finance and "Waiting for Marcus Bell (finance) to confirm. Don't chase." for everyone else;
  - "Unpaid", with the no-match message;
  - "Contact left";
  - "Low rating";
  - "Open [n] business days" for open tickets that aren't already warnings.

  If there are no problems, one line: "Invoices, contacts and tickets: no issues".
- **Offer:**
  - The offer is one line.
  - If the price per seat differs from the list price, add one line under it, for example "Current price $60 a seat, list price $68".
  - An expander titled "If they push back: smaller renewal".
- **Larger account:** for Enterprise accounts, the line "Larger account: Book a call before sending terms." above the actions.
- **"All tickets (n)" expander:** each ticket shows ID, date, subject, its full message (never cut short), status and rating. The right side shows "Flagged", "Dismissed by [name], [date] · Undo", or nothing.
- **Sources:** on hover only, with a `title` attribute.
- **Actions:** Draft email (the main button), Hand to finance, Log minutes. Each opens a panel under the buttons.

### "Not relevant" button

One click, no reason needed. It:

- hides the warning;
- moves the account out of "Act today" if that was its only reason;
- records who clicked and when, and counts it on the Weekly page;
- stays dismissed for that ticket ID after new uploads, while new tickets from the same customer are still checked.

The ticket stays under "All tickets" with "Dismissed by [name], [date] · Undo". Nothing changes in Zendesk or the data files.

### Draft email

- Code fills the renewal email template with the brief's facts. There's no AI in this step.
- For Enterprise accounts, the email asks to book a call. For others, it invites the customer to reply with any changes.
- An editable text area with a Copy button, and the note "Nothing is sent from the app."
- Remove the template's promise that the invoice arrives "about two weeks before" renewal. Invoices are issued on the renewal date.

### Hand to finance

- Editable fields, pre-filled from the brief: seats, plan, annual price, billing contact.
- A warning if the billing contact has left.
- A Copy button that copies the edited values.

### Log minutes

- Minutes plus a type: Prep, Rescue or Rule upkeep.
- Rule upkeep counts toward the team's 4-hour target.

### Settings (rule owner only)

Other roles see "Settings are for the rule owner", with a link to switch to Lucia Bell.

- **AI ticket reader:** the on/off switch and its status (key set or precomputed, and the unread count).
- **Thresholds:** renewal window, ticket open days, low rating, data age.
- **Data uploads:** the as-of date per source, Upload export, column mapping.
- **Rules file for the Google Sheet:** Download. The file contains the rules, the phrase list with types and a `rules_as_of` date. The sheet turns amber when its rules are older than the latest export.
- **Phrase list:** each phrase shows its type and a remove link. Add a phrase with a text field, a type dropdown and an Add button. The explanation reads "Tickets containing any of these get a warning, even with AI switched off."

### Weekly

- Three tiles:
  - team prep hours against the 4-hour target, including rule upkeep;
  - rescue hours, tracked separately;
  - how many account managers used the app that week.
- One row per person: accounts touched, prep minutes, rescue minutes, "Not relevant" count. Lucia's row shows rule upkeep.
- Week 1 report: minutes split into catch-up renewals and new renewals.

## Demo accounts (verified tickets)

- **Quill & Corbin LLP (T880035):** termination notice, tagged Billing and solved, with healthy numbers.
- **Moreau Legal (T880818):** legal threat, still pending, also caught by the open-ticket backstop.
- **Nair Strategy (T880701):** data leak, rated 5.
- **Haddad Strategy (T881000):** not continuing, rated 4.
- **Castellano, Crane & Co (C1188):** overdue invoice, but the payment arrived unmatched on 30 Oct, so a hold must appear.
- **Glover Strategy:** an unpaid Enterprise account with low usage. Act today, with the no-match message and the larger-account line.
- **False alarms for "Not relevant":** T880080 (a PO box closing) and T880825 (cancelling an invite).

## Tests

- Run the AI over all 1,041 tickets. Report how many of these known cases it catches: T880035, T880514, T880410, T880685, T881000, T880701, T880818. Also report its false alarms.
- Every quote passes the quote check.
- A hold never clears from older data.
- The amber banner appears when data is stale.
- A renamed column triggers mapping, and a failed upload doesn't replace data.
- "Not relevant" survives a re-upload, and Undo restores the warning.
- Roles: only the rule owner sees Settings, and only finance can confirm a hold.

## Build order

1. The choose-who-you-are screen, roles, data loading, rules, the queue and the brief.
2. Renewal status, the payment hold and data age.
3. The AI reader, with precomputed results, the quote check and "Not relevant".
4. Settings: thresholds, typed phrases, AI switch, uploads with mapping, the rules file.
5. Log minutes and the Weekly view.
6. Draft email and Hand to finance.
7. README and tests.
