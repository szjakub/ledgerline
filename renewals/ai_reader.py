"""AI ticket reader. Asks the Anthropic API one question about each support ticket.

    python ai_reader.py precompute   read every ticket and save ai_results.json for offline demos
    python ai_reader.py report       show which known cases the saved results catch, and every other flag
"""
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import data
import rules

RESULTS_FILE = Path(__file__).with_name('ai_results.json')
API_URL = 'https://api.anthropic.com/v1/messages'
FLAGS = ['leaving', 'legal_threat', 'data_leak', 'none']
KNOWN_CASES = ['T880035', 'T880514', 'T880410', 'T880685', 'T881000', 'T880701', 'T880818']
EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
SYSTEM = """You read one support ticket sent to Ledgerline, a billing software company, by one of its customers.

Answer one question: in this ticket, is the customer
- leaving: cancelling, terminating or not renewing their Ledgerline subscription, or moving to another vendor;
- legal_threat: threatening legal action against Ledgerline;
- data_leak: reporting that confidential data was exposed to someone who should not see it;
- or none of these.

Cancelling something else (an invite, an invoice, a payment, a user, an address) is not leaving. Asking how to cancel, or complaining, is not enough on its own.

Return the flag and quote: the single sentence from the ticket that supports the flag, copied exactly, character for character. For none, quote is an empty string."""
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['flag', 'quote'],
          'properties': {'flag': {'type': 'string', 'enum': FLAGS}, 'quote': {'type': 'string'}}}

log = logging.getLogger(__name__)
_running = threading.Lock()


def api_key():
    return os.environ.get('ANTHROPIC_API_KEY', '')


def redact(ticket):
    """The text sent to the API: no requester name or email address."""
    text = EMAIL.sub('[email removed]', f"Subject: {ticket['subject']}\n\n{ticket['body']}")
    name = ticket['requester_name'].strip()
    for part in [name] + name.split()[:1]:
        if part:
            text = re.sub(rf'\b{re.escape(part)}\b', '[name removed]', text)
    return text


def squash(s):
    return ' '.join(s.split())


def call_api(text):
    body = {'model': os.environ.get('ANTHROPIC_MODEL', 'claude-opus-5-5'), 'max_tokens': 8000,
            'system': SYSTEM, 'messages': [{'role': 'user', 'content': text}],
            'output_config': {'effort': 'medium', 'format': {'type': 'json_schema', 'schema': SCHEMA}},
            'fallbacks': 'default'}
    request = urllib.request.Request(API_URL, data=json.dumps(body).encode(), headers={
        'content-type': 'application/json', 'x-api-key': api_key(), 'anthropic-version': '2026-10-21',
        'anthropic-beta': 'server-side-fallback-2026-07-01'})
    with urllib.request.urlopen(request, timeout=180) as response:
        message = json.load(response)
    if message.get('stop_reason') != 'end_turn':
        raise RuntimeError(f"stop_reason {message.get('stop_reason')}")
    return json.loads(''.join(b['text'] for b in message['content'] if b['type'] == 'text'))


def read_ticket(ticket, call=call_api):
    """Return (flag, quote, state, note). One retry; after a second failure the ticket stays 'not_read'."""
    text = redact(ticket)
    error = None
    for attempt in (1, 2):
        try:
            answer = call(text)
            flag, quote = answer['flag'], answer['quote'].strip()
            if flag not in FLAGS:
                raise ValueError(f'unknown flag {flag!r}')
            break
        except Exception as e:  # any failure counts: network, HTTP status, refusal, bad JSON
            error = e
            if attempt == 1:
                time.sleep(2)
    else:
        log.warning('Ticket %s not read: %s', ticket['ticket_id'], error)
        return 'none', '', 'not_read', str(error)[:300]
    if flag == 'none':
        return 'none', '', 'read', ''
    if not quote or squash(quote) not in squash(text):
        log.warning('Ticket %s: quote is not in the ticket, treated as none: %r', ticket['ticket_id'], quote)
        return 'none', '', 'read', f'Quote check failed for {flag}: {quote[:300]}'
    return flag, quote, 'read', ''


def save(db, ticket_id, flag, quote, state, note):
    with db:
        db.execute('INSERT OR REPLACE INTO ai_results VALUES (?, ?, ?, ?, ?)', (ticket_id, flag, quote, state, note))


def load_saved(db):
    """Load the committed precomputed results, keeping anything read since."""
    if RESULTS_FILE.exists():
        saved = json.loads(RESULTS_FILE.read_text(encoding='utf-8'))
        with db:
            db.executemany('INSERT OR IGNORE INTO ai_results VALUES (?, ?, ?, ?, ?)',
                           [(tid, r['flag'], r['quote'], r['state'], r['note']) for tid, r in saved.items()])


def window_tickets(db, unread_only=True):
    end = (rules.TODAY + timedelta(days=rules.rules(db)['renewal_window_days'])).isoformat()
    sql = ("SELECT t.* FROM tickets t JOIN customers c ON c.customer_id = t.customer_id "
           "WHERE c.status = 'active' AND c.renewal_date BETWEEN ? AND ?")
    if unread_only:
        sql += " AND t.ticket_id NOT IN (SELECT ticket_id FROM ai_results WHERE state = 'read')"
    return db.execute(sql, (rules.TODAY.isoformat(), end)).fetchall()


def read_pending(db_path):
    """Read every ticket of accounts in the renewal window that has no result yet, past tickets included."""
    if not api_key() or not _running.acquire(blocking=False):
        return
    try:
        db = data.connect(db_path)
        if rules.rules(db)['ai_on']:
            for t in window_tickets(db):
                save(db, t['ticket_id'], *read_ticket(dict(t)))
        db.close()
    finally:
        _running.release()


def start(db_path):
    if api_key():
        threading.Thread(target=read_pending, args=(db_path,), daemon=True).start()


def precompute(db, workers=8):
    saved = json.loads(RESULTS_FILE.read_text(encoding='utf-8')) if RESULTS_FILE.exists() else {}
    todo = [dict(t) for t in db.execute('SELECT * FROM tickets ORDER BY ticket_id')
            if saved.get(t['ticket_id'], {}).get('state') != 'read']
    print(f'Reading {len(todo)} tickets with {workers} workers...')
    with ThreadPoolExecutor(workers) as pool:
        for n, (t, result) in enumerate(zip(todo, pool.map(read_ticket, todo)), start=1):
            saved[t['ticket_id']] = dict(zip(['flag', 'quote', 'state', 'note'], result))
            if n % 50 == 0 or n == len(todo):
                RESULTS_FILE.write_text(json.dumps(saved, indent=1, sort_keys=True), encoding='utf-8')
                print(f'  {n} of {len(todo)}')
    for tid, r in saved.items():
        save(db, tid, r['flag'], r['quote'], r['state'], r['note'])


def report(db):
    saved = json.loads(RESULTS_FILE.read_text(encoding='utf-8'))
    texts = {t['ticket_id']: redact(dict(t)) for t in db.execute('SELECT * FROM tickets')}
    caught = [t for t in KNOWN_CASES if saved.get(t, {}).get('flag', 'none') != 'none']
    print(f'Tickets with a result: {sum(r["state"] == "read" for r in saved.values())} of {len(texts)}; '
          f'not read: {sum(r["state"] == "not_read" for r in saved.values())}')
    print(f'Known cases caught: {len(caught)} of {len(KNOWN_CASES)}')
    for t in KNOWN_CASES:
        print(f'  {t}: {saved.get(t, {}).get("flag", "no result")}')
    others = [(t, r) for t, r in sorted(saved.items()) if r['flag'] != 'none' and t not in KNOWN_CASES]
    print(f'Other flags, false alarms unless a person confirms them: {len(others)}')
    for t, r in others:
        print(f'  {t} {r["flag"]}: {r["quote"]}')
    failed = [t for t, r in saved.items() if r['flag'] != 'none' and squash(r['quote']) not in squash(texts.get(t, ''))]
    rejected = [t for t, r in saved.items() if r['note'].startswith('Quote check failed')]
    print(f'Flags whose quote is not in the ticket: {len(failed)}; answers rejected by the quote check: {len(rejected)}')


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    command = sys.argv[1] if len(sys.argv) > 1 else ''
    db = data.connect(data.DB_PATH)
    data.init_db(db)
    if command == 'precompute':
        if not api_key():
            sys.exit('Set ANTHROPIC_API_KEY first.')
        precompute(db)
        report(db)
    elif command == 'report':
        if not RESULTS_FILE.exists():
            sys.exit(f'No {RESULTS_FILE.name} yet. Run: python ai_reader.py precompute')
        report(db)
    else:
        sys.exit(__doc__)
