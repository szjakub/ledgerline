"""Renewal rules. Code computes every number, group and reason on the queue and the brief."""
import re
from collections import defaultdict
from datetime import date, timedelta

from markupsafe import Markup, escape

from data import DATA_ROOM, PHRASE_TYPES, RULES

# The data room is a snapshot taken on 31 Oct 2026, so the app treats that day as today.
TODAY = date(2026, 10, 31)
STATUSES = ['Not started', 'Brief reviewed', 'Offer agreed', 'Terms sent', 'Renewed', 'Lost']
RANK = {'Not started': 0, 'Brief reviewed': 1, 'Offer agreed': 2, 'Terms sent': 3, 'Renewed': 4, 'Lost': 4}
ROLES = {'Account manager': 'Queue, briefs and logging minutes',
         'Rule owner': 'Everything, plus Settings',
         'Finance': 'Everything, plus confirming held payments'}
RULE_OWNER, FINANCE = 'Lucia Bell', 'Marcus Bell'
# Usage data tracks only these Growth features; approval rules and scheduled reports aren't in it.
TRACKED_FEATURES = {'retainers': 'uses_retainers', 'milestone billing': 'uses_milestones'}
INVOICE_REF = re.compile(r'inv(?:oice)?[\s#:-]*(\d{5})', re.I)
NO_MATCH = ('No matching payment found. Bank payments can take 3 to 5 working days to post. '
            'Check with finance before chasing.')


def read_pricing():
    text = (DATA_ROOM / 'docs/pricing_and_packaging.md').read_text(encoding='utf-8')
    plans = {}
    for m in re.finditer(r'^\| (\w+) \| \$(\d+) \| \$\d+ \| (none|\$[\d,]+) \| (\d+) \|$', text, re.M):
        fee = 0 if m[3] == 'none' else int(m[3][1:].replace(',', ''))
        plans[m[1]] = {'price': int(m[2]), 'fee': fee, 'minimum': int(m[4])}
    growth = re.search(r'\*\*Growth\*\*: everything in Core, plus (.+)\.', text)[1]
    features = re.split(r', | and ', growth)
    return plans, [TRACKED_FEATURES[f] for f in features if f in TRACKED_FEATURES]


def read_email_template():
    text = (DATA_ROOM / 'docs/templates/renewal.md').read_text(encoding='utf-8')
    section = text.split('## Renewal notice, 60 days out', 1)[1].split('\n---', 1)[0]
    subject, body = section.split('**Subject:**', 1)[1].split('\n', 1)
    return subject.strip(), body.strip()


PRICING, GROWTH_USAGE_COLUMNS = read_pricing()
EMAIL_TEMPLATE = read_email_template()


def usd(n):
    return f'${n:,.0f}' if n == int(n) else f'${n:,.2f}'


def usd_k(n):
    return f'${n / 1000:.1f}K'


def short(d):
    d = date.fromisoformat(str(d)[:10])
    return f'{d.day} {d:%b}'


def long(d):
    d = date.fromisoformat(str(d)[:10])
    return f'{d.day} {d:%b %Y}'


def rules(db):
    values = {r['key']: r['value'] for r in db.execute('SELECT key, value FROM settings')}
    out = {k: (values[k] if k == 'catch_up_date' else int(values[k])) for k, _, _ in RULES}
    out['ai_on'] = values.get('ai_on') == '1'
    return out


def business_days(start, end):
    """Weekdays from start up to, not including, end."""
    n, d = 0, start
    while d < end:
        n += d.weekday() < 5
        d += timedelta(days=1)
    return n


def month_minus(m, n):
    y, mo = map(int, m.split('-'))
    t = y * 12 + mo - 1 - n
    return f'{t // 12:04d}-{t % 12 + 1:02d}'


def sentences(text):
    return [s.strip() for s in re.split(r'(?<=[.!?])\s+|\n+', text) if s.strip()]


def first_sentence(t):
    for s in sentences(t['body']):
        if not (s.endswith(',') and len(s.split()) <= 3):  # skip "Hi team," and the like
            return re.sub(r'^hi there\s*-\s*', '', s, flags=re.I)
    return t['subject']


def highlight(quote, phrases):
    html = str(escape(quote))
    if phrases:
        pattern = '|'.join(re.escape(str(escape(p))) for p in sorted(phrases, key=len, reverse=True))
        html = re.sub(f'({pattern})', r'<mark>\1</mark>', html, flags=re.I)
    return Markup(html)


def first_word(name):
    m = re.match(r'[A-Za-z0-9]+', name)
    return m[0].lower() if m else ''


def as_of_dates(db):
    return {r['name']: r['as_of'] for r in db.execute('SELECT name, as_of FROM sources')}


def stale_sources(db, S=None):
    S = S or rules(db)
    return [(name, d) for name, d in as_of_dates(db).items()
            if (TODAY - date.fromisoformat(d)).days > S['data_age_days']]


def refresh_holds(db):
    """Hold overdue invoices that an unmatched receipt may have paid; clear holds only from newer payments data."""
    pay_as_of = as_of_dates(db)['payments']
    with db:
        for h in db.execute('SELECT * FROM holds WHERE cleared_on IS NULL AND created_as_of < ?',
                            (pay_as_of,)).fetchall():
            if db.execute("SELECT 1 FROM payments WHERE invoice_id = ? AND applied_date != ''",
                          (h['invoice_id'],)).fetchone():
                db.execute('UPDATE holds SET cleared_on = ?, cleared_how = ? WHERE invoice_id = ?',
                           (TODAY.isoformat(), f'shown applied in the payments export of {short(pay_as_of)}',
                            h['invoice_id']))
        holds = db.execute('SELECT * FROM holds').fetchall()
        held = {h['invoice_id'] for h in holds}
        used = {h['payment_id'] for h in holds if not h['cleared_on']}
        names = {r['customer_id']: r['name'] for r in db.execute('SELECT customer_id, name FROM customers')}
        receipts = db.execute("SELECT * FROM payments WHERE invoice_id = '' ORDER BY received_date").fetchall()
        overdue = db.execute('SELECT * FROM ar_aging WHERE days_past_due > 0 ORDER BY due_date, invoice_id')
        for inv in overdue.fetchall():
            if inv['invoice_id'] in held:
                continue
            for p in receipts:
                if p['payment_id'] in used:
                    continue
                cited = {f'INV-{n}' for n in INVOICE_REF.findall(p['memo'])}
                if cited:  # a receipt that cites an invoice number matches only by memo
                    match = inv['invoice_id'] in cited
                else:
                    word = first_word(names.get(inv['customer_id'], ''))
                    match = (abs(p['amount'] - inv['amount']) <= 0.01 and word
                             and word in p['payer_name'].lower())
                if match:
                    db.execute('INSERT INTO holds (invoice_id, payment_id, customer_id, created_as_of) '
                               'VALUES (?, ?, ?, ?)',
                               (inv['invoice_id'], p['payment_id'], inv['customer_id'], pay_as_of))
                    used.add(p['payment_id'])
                    break


def people(db):
    ids = {r['name']: r['employee_id'] for r in db.execute('SELECT * FROM employees')}
    ams = sorted({r[0] for r in db.execute(
        "SELECT account_manager FROM customers WHERE status = 'active' AND account_manager != ''")})
    out = [{'id': ids.get(n, n), 'name': n, 'role': 'Account manager'} for n in ams]
    out += [{'id': ids.get(RULE_OWNER, RULE_OWNER), 'name': RULE_OWNER, 'role': 'Rule owner'},
            {'id': ids.get(FINANCE, FINANCE), 'name': FINANCE, 'role': 'Finance'}]
    return out


def group_rows(db, sql, params=()):
    out = defaultdict(list)
    for r in db.execute(sql, params):
        out[r['customer_id']].append(dict(r))
    return out


def opportunity_status(opps, renewal):
    year_before = (date.fromisoformat(renewal) - timedelta(days=365)).isoformat()
    current = [o for o in opps if o['type'] == 'Renewal' and o['created_date'] > year_before]
    if not current:
        return 'Not started'
    stage = max(current, key=lambda o: o['created_date'])['stage']
    stage = {'Closed won': 'Renewed', 'Closed lost': 'Lost'}.get(stage, stage.replace('Renewal: ', '').capitalize())
    return stage if stage in RANK else 'Not started'


def accounts(db):
    """Every active account renewing inside the window, with its brief worked out."""
    S = rules(db)
    everyone = people(db)
    names = {p['name']: p['id'] for p in everyone}
    person_names = {p['id']: p['name'] for p in everyone}
    end = (TODAY + timedelta(days=S['renewal_window_days'])).isoformat()
    custs = db.execute("SELECT * FROM customers WHERE status = 'active' AND renewal_date BETWEEN ? AND ?",
                       (TODAY.isoformat(), end)).fetchall()
    contracts = group_rows(db, 'SELECT * FROM contracts')
    contacts = group_rows(db, 'SELECT * FROM contacts')
    latest_month = db.execute('SELECT max(month) FROM usage').fetchone()[0]
    usage = group_rows(db, 'SELECT * FROM usage WHERE month >= ?', (month_minus(latest_month, 3),))
    nps = group_rows(db, 'SELECT * FROM nps ORDER BY responded_on')
    tickets = group_rows(db, 'SELECT * FROM tickets ORDER BY created_at')
    opps = group_rows(db, "SELECT * FROM opportunities WHERE type = 'Renewal'")
    overdue = group_rows(db, 'SELECT * FROM ar_aging WHERE days_past_due > 0 ORDER BY due_date')
    holds = {h['invoice_id']: dict(h) for h in db.execute(
        'SELECT h.*, p.amount, p.received_date, p.payer_name, p.memo FROM holds h '
        'LEFT JOIN payments p ON p.payment_id = h.payment_id')}
    log = {}
    for r in db.execute('SELECT * FROM status_log ORDER BY rowid'):
        log[(r['customer_id'], r['renewal_date'])] = r
    dismissed = {r['ticket_id']: r for r in db.execute('SELECT * FROM dismissals')}
    ai = {r['ticket_id']: r for r in db.execute("SELECT * FROM ai_results WHERE state = 'read'")}
    phrases = db.execute('SELECT * FROM phrases ORDER BY phrase').fetchall()
    nps_cutoff = (TODAY - timedelta(days=round(S['nps_stale_months'] * 365 / 12))).isoformat()

    out = []
    for c in custs:
        cid = c['customer_id']
        a = {'id': cid, 'name': c['name'], 'am': c['account_manager'],
             'am_id': names.get(c['account_manager'], c['account_manager']),
             'renewal': c['renewal_date'], 'arr': c['current_arr'],
             'days': (date.fromisoformat(c['renewal_date']) - TODAY).days}
        a['enterprise'] = c['plan'] == 'Enterprise'

        # Status: the account manager's latest choice, else the HubSpot renewal deal stage.
        entry = log.get((cid, c['renewal_date']))
        if entry:
            a['status'], a['status_by'], a['status_on'] = (
                entry['status'], person_names.get(entry['person_id'], entry['person_id']), entry['on_date'])
        else:
            a['status'], a['status_by'], a['status_on'] = opportunity_status(opps[cid], c['renewal_date']), None, None
        rank = RANK[a['status']]
        a['terms_sent'] = rank >= 3

        # Usage: latest month against three months earlier.
        months = {u['month']: u for u in usage[cid]}
        u = months.get(latest_month)
        a['usage'] = None
        risk = False
        if u:
            pct = 100 * u['active_users'] / u['seats_licensed'] if u['seats_licensed'] else 0
            before = months.get(month_minus(latest_month, 3))
            drop = None
            if before and before['seats_licensed']:
                drop = 100 * before['active_users'] / before['seats_licensed'] - pct
            low = pct < S['usage_low_pct']
            dropped = drop is not None and drop >= S['usage_drop_points']
            risk = low or dropped
            a['usage'] = {'active': u['active_users'], 'licensed': u['seats_licensed'], 'pct': round(pct),
                          'low': low, 'drop': round(drop) if drop is not None else None,
                          'growth_features': any(u[col] == 'yes' for col in GROWTH_USAGE_COLUMNS)}
        a['usage_risk'] = risk

        last = nps[cid][-1] if nps[cid] else None
        a['nps'] = last and {'score': last['score'], 'on': last['responded_on'],
                             'stale': last['responded_on'] < nps_cutoff}

        # Contacts: who to write to, and billing contacts who have left.
        billing = [p for p in contacts[cid] if 'billing' in p['role'].lower()]
        active = [p for p in billing if p['status'] == 'active'] or \
                 [p for p in contacts[cid] if p['status'] == 'active']
        a['contact'] = active[0] if active else None
        a['left'] = [p for p in billing if p['status'].lower().startswith('left')]

        # Tickets: warnings from the AI reader and the phrase list, then the backstops.
        warnings, ticket_rows = [], []
        for t in tickets[cid]:
            t = dict(t)
            text = f"{t['subject']} {t['body']}".lower()
            matched = [p for p in phrases if p['phrase'].lower() in text]
            found = ai.get(t['ticket_id']) if S['ai_on'] else None
            if found and found['flag'] not in PHRASE_TYPES:
                found = None
            t['open_days'] = (business_days(date.fromisoformat(t['created_at'][:10]), TODAY)
                              if t['status'] in ('open', 'pending') else None)
            t['flagged'] = False
            t['dismissed'] = None
            if found or matched:
                if t['ticket_id'] in dismissed:
                    d = dismissed[t['ticket_id']]
                    t['dismissed'] = {'by': person_names.get(d['person_id'], d['person_id']), 'on': d['on_date']}
                else:
                    kind = found['flag'] if found else matched[0]['type']
                    words = [p['phrase'] for p in matched]
                    if found:
                        quote = found['quote']
                    else:
                        quote = next((s for s in sentences(t['body']) if any(w.lower() in s.lower() for w in words)),
                                     t['subject'])
                    listed = ', '.join(f'"{w}"' for w in words)
                    if found:
                        how = f'Found by AI · also matched {listed}' if words else 'Found by AI'
                    else:
                        how = f'Matched {listed} · phrase list'
                    by = ' and '.join((['AI'] if found else []) + (['the phrase list'] if matched else []))
                    warnings.append({'ticket': t, 'type': PHRASE_TYPES[kind], 'how': how, 'ai': bool(found),
                                     'quote': highlight(quote, words), 'by': by})
                    t['flagged'] = True
            ticket_rows.append(t)
        a['tickets'] = ticket_rows
        warnings.sort(key=lambda w: not w['ai'])  # AI findings first, so they lead the queue reason
        a['warnings'] = warnings

        # Problems only: holds, unpaid invoices, contacts who left, low ratings, open tickets.
        problems, fine = [], []
        unpaid = has_hold = False
        for inv in overdue[cid]:
            late = (TODAY - date.fromisoformat(inv['due_date'])).days
            facts = [('Invoice', inv['invoice_id']), ('Amount', usd(inv['amount'])),
                     ('Overdue', f"{late} day{'s' * (late != 1)}")]
            h = holds.get(inv['invoice_id'])
            if h and h['cleared_on']:
                who = f"confirmed by {person_names.get(h['cleared_by'], h['cleared_by'])}" if h['cleared_by'] \
                    else h['cleared_how']
                fine.append(f"Invoice {inv['invoice_id']}, {usd(inv['amount'])} paid · {who}, {short(h['cleared_on'])}")
            elif h:
                has_hold = True
                memo = f', memo "{h["memo"]}"' if h['memo'] else ''
                problems.append({'kind': 'hold', 'label': 'Payment may have arrived', 'invoice': inv['invoice_id'],
                                 'source': 'Sources: ar_aging.csv, payments.csv',
                                 'facts': facts + [('Payment received', short(h['received_date']))],
                                 'note': f"Bank payment {h['payment_id']} from {h['payer_name']}{memo}, not yet matched."})
            else:
                unpaid = True
                problems.append({'kind': 'unpaid', 'label': 'Unpaid invoice', 'facts': facts, 'note': NO_MATCH,
                                 'source': 'Sources: ar_aging.csv, payments.csv'})
        for p in a['left']:
            name = f"{p['first_name']} {p['last_name']}"
            now = f"{a['contact']['first_name']} {a['contact']['last_name']}" if a['contact'] else 'None on file'
            detail = p['status'].split(';', 1)[1].strip() if ';' in p['status'] else ''
            problems.append({'kind': 'left', 'label': 'Billing contact left', 'source': 'Source: contacts.csv',
                             'facts': [('Left the firm', name), ('Current contact', now)],
                             'note': f'{name} is {detail}.' if detail else None})
        for t in ticket_rows:
            if t['flagged']:
                continue
            opened = [('Opened', short(t['created_at'])), ('Status', t['status'].capitalize())]
            if t['open_days'] is not None and t['open_days'] > S['ticket_open_days']:
                problems.append({'kind': 'open', 'label': 'Open ticket', 'days': t['open_days'],
                                 'facts': [('Ticket', t['ticket_id']), ('Open for', f"{t['open_days']} business days")]
                                          + opened, 'note': first_sentence(t), 'quote': True,
                                 'source': 'Source: tickets.csv'})
            elif t['csat_rating'] is not None and t['csat_rating'] <= S['low_rating']:
                problems.append({'kind': 'low', 'label': 'Low rating', 'source': 'Source: tickets.csv',
                                 'facts': [('Ticket', t['ticket_id']), ('Rating', f"{t['csat_rating']} of 5")] + opened,
                                 'note': first_sentence(t), 'quote': True})
        a['problems'], a['fine'] = problems, fine

        # Offer: current terms, plus a right-sized fallback.
        k = max(contracts[cid], key=lambda r: r['term_start']) if contracts[cid] else None
        a['plan'] = k['plan'] if k else c['plan']
        a['seats'] = k['seats'] if k else c['current_seats']
        list_price = PRICING[a['plan']]['price']
        price = k['price_per_seat_per_month'] if k else list_price
        fee = k['platform_fee'] if k else PRICING[a['plan']]['fee']
        a['annual'] = a['seats'] * price * 12 + fee
        a['price'] = price
        a['offer'] = f"Renew {a['seats']} {a['plan']} seats at {usd(price)} a month = {usd(a['annual'])} a year"
        a['offer_notes'] = ([f'Includes the {usd(fee)} platform fee.'] if fee else []) + \
            ([f'Current price {usd(price)} a seat, list price {usd(list_price)}.'] if price != list_price else [])
        a['smaller'] = smaller_renewal(a, price)

        # Queue placement and the one reason shown.
        required = (3 if a['days'] <= S['terms_by_days'] else 2 if a['days'] <= S['offer_by_days']
                    else 1 if a['days'] <= S['review_by_days'] else 0)
        soon = a['days'] <= S['act_today_days'] and risk
        ent_unpaid = a['enterprise'] and unpaid and risk
        if rank >= 4:
            a['group'] = 'done'
        elif warnings or soon or ent_unpaid:
            a['group'] = 'act'
        elif rank < required:
            a['group'] = 'behind'
        else:
            a['group'] = 'ok'
        a['source'] = ('ai' if warnings[0]['ai'] else 'phrase') if warnings else None
        ticket_problem = next((p for p in problems if p['kind'] in ('open', 'low')), None)
        if a['group'] == 'done':
            a['reason'] = a['status']
        elif warnings:
            a['reason'] = warnings[0]['type']
        elif soon:
            a['reason'] = f"Renews in {a['days']} day{'s' * (a['days'] != 1)}, low usage"
        elif ent_unpaid:
            a['reason'] = 'Unpaid invoice, low usage'
        elif has_hold:
            a['reason'] = 'Payment may have arrived'
        elif unpaid:
            a['reason'] = 'Unpaid invoice'
        elif ticket_problem:
            a['reason'] = ('Low ticket rating' if ticket_problem['kind'] == 'low'
                           else f"Ticket open {ticket_problem['days']} business days")
        elif risk:
            a['reason'] = (f"Low usage, {a['usage']['pct']}% of seats" if a['usage']['low']
                           else f"Usage down {a['usage']['drop']} points in 3 months")
        else:
            a['reason'] = next_checkpoint(a, rank, S)
        a['catch_up'] = rank < required
        out.append(a)
    return out


def smaller_renewal(a, price):
    u = a['usage']
    if not u:
        return None
    plan = 'Core' if a['plan'] == 'Growth' and not u['growth_features'] else a['plan']
    minimum = PRICING[plan]['minimum']
    seats = max(u['active'], minimum)
    if plan == a['plan'] and seats >= a['seats']:
        return f"No smaller option: {u['active']} of {a['seats']} seats are in use."
    each = price if plan == a['plan'] else PRICING[plan]['price']
    annual = seats * each * 12 + PRICING[plan]['fee']
    why = [f"{u['active']} in use"]
    if u['active'] < minimum:
        why.append(f'{plan} minimum {minimum}')
    if plan != a['plan']:
        why.append('no Growth features used')
    return f"{seats} {plan} seats = {usd(annual)} a year ({', '.join(why)})"


def next_checkpoint(a, rank, S):
    if rank >= 3:
        return a['status']
    name, n = [('Review brief', S['review_by_days']), ('Agree offer', S['offer_by_days']),
               ('Send terms', S['terms_by_days'])][rank]
    renewal = date.fromisoformat(a['renewal'])
    due = renewal - timedelta(days=n)
    if due < TODAY:
        due = min(date.fromisoformat(S['catch_up_date']), renewal)
    return f'{name} by {short(due)}'


def draft_email(a):
    subject, body = EMAIL_TEMPLATE
    ask = ('Could we book a call before then to go through it? Reply with a time that suits you.'
           if a['enterprise'] else "If you'd like to change anything before then, just reply to this email.")
    # Invoices are issued on the renewal date, not two weeks before.
    body = body.replace("We'll send the renewal invoice about two weeks before {{renewal_date}}.",
                        'Your invoice will be issued on the renewal date.')
    body = body.replace('Any questions, reply here or grab time with me: {{calendar_link}}', ask)
    renewal = date.fromisoformat(a['renewal'])
    values = {'first_name': a['contact']['first_name'] if a['contact'] else 'there', 'company': a['name'],
              'renewal_date': f'{renewal.day} {renewal:%B %Y}', 'plan': a['plan'], 'seat_count': a['seats'],
              'amount': usd(a['annual']), 'account_manager': a['am']}
    text = f'Subject: {subject}\n\n{body}'
    for key, value in values.items():
        text = text.replace('{{' + key + '}}', str(value))
    return text


def week_bounds():
    start = TODAY - timedelta(days=TODAY.weekday())
    return start, start + timedelta(days=6)


def weekly(db):
    start, end = [d.isoformat() for d in week_bounds()]
    S = rules(db)
    rows = []
    for p in people(db):
        touched = db.execute("SELECT count(DISTINCT customer_id) FROM activity WHERE person_id = ? "
                             "AND customer_id != '' AND on_date BETWEEN ? AND ?", (p['id'], start, end)).fetchone()[0]
        mins = {k: n for k, n in db.execute('SELECT kind, sum(minutes) FROM minutes WHERE person_id = ? '
                                            'AND on_date BETWEEN ? AND ? GROUP BY kind', (p['id'], start, end))}
        nr = db.execute('SELECT count(*) FROM dismissals WHERE person_id = ? AND on_date BETWEEN ? AND ?',
                        (p['id'], start, end)).fetchone()[0]
        used = db.execute('SELECT 1 FROM activity WHERE person_id = ? AND on_date BETWEEN ? AND ?',
                          (p['id'], start, end)).fetchone() is not None
        rows.append({**p, 'touched': touched, 'prep': mins.get('Prep', 0), 'rescue': mins.get('Rescue', 0),
                     'upkeep': mins.get('Rule upkeep', 0), 'not_relevant': nr, 'used': used})
    split = {k: n for k, n in db.execute("SELECT catch_up, sum(minutes) FROM minutes WHERE kind != 'Rule upkeep' "
                                         "AND on_date BETWEEN ? AND ? GROUP BY catch_up", (start, end))}
    ams = [r for r in rows if r['role'] == 'Account manager']
    return {'start': start, 'rows': rows, 'target': S['prep_target_hours'],
            'prep': sum(r['prep'] + r['upkeep'] for r in rows), 'rescue': sum(r['rescue'] for r in rows),
            'using': sum(r['used'] for r in ams), 'ams': len(ams),
            'catch_up_minutes': split.get(1, 0), 'new_minutes': split.get(0, 0)}
