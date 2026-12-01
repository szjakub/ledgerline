"""Data room loading, the SQLite schema and export uploads."""
import csv
import io
import os
import re
import sqlite3
from datetime import date
from pathlib import Path

DATA_ROOM = Path(__file__).resolve().parent.parent / 'ledgerline-data-room'
DATA_ROOM_AS_OF = '2026-10-31'
DB_PATH = os.environ.get('LEDGERLINE_DB', str(Path(__file__).with_name('renewals.db')))


# Column types. Each converter raises ValueError with a message the rule owner can act on.
def req(v):
    if not v.strip():
        raise ValueError('is empty')
    return v.strip()


def txt(v):
    return v.strip()


def whole(v):
    try:
        return int(v)
    except ValueError:
        raise ValueError(f'is "{v}", expected a whole number')


def opt_whole(v):
    return whole(v) if v.strip() else None


def money(v):
    try:
        return round(float(v), 2)
    except ValueError:
        raise ValueError(f'is "{v}", expected an amount')


def day(v):
    try:
        return date.fromisoformat(v.strip()[:10]).isoformat()
    except ValueError:
        raise ValueError(f'is "{v}", expected a date like 2026-10-31')


def opt_day(v):
    return day(v) if v.strip() else ''


def stamp(v):
    day(v)
    return v.strip()


def month(v):
    if not re.fullmatch(r'\d{4}-\d{2}', v.strip()):
        raise ValueError(f'is "{v}", expected a month like 2026-10')
    return v.strip()


# The columns the app uses from each source, in table order.
FIELDS = {
    'customers': dict(customer_id=req, name=req, plan=req, status=req, current_seats=whole,
                      current_arr=money, renewal_date=opt_day, account_manager=txt),
    'contacts': dict(contact_id=req, customer_id=req, first_name=txt, last_name=txt, email=txt,
                     role=txt, status=txt),
    'contracts': dict(customer_id=req, term_start=day, term_end=day, plan=req, seats=whole,
                      price_per_seat_per_month=money, platform_fee=money, arr=money),
    'invoices': dict(invoice_id=req, customer_id=req, issue_date=day, due_date=day, amount=money,
                     status=txt, paid_date=opt_day),
    'payments': dict(payment_id=req, received_date=day, amount=money, payer_name=txt, memo=txt,
                     applied_date=opt_day, invoice_id=txt),
    'ar_aging': dict(invoice_id=req, customer_id=req, due_date=day, amount=money,
                     days_past_due=whole, status=txt),
    'opportunities': dict(opportunity_id=req, type=txt, customer_id=txt, stage=txt,
                          created_date=day, close_date=opt_day, expected_close_date=opt_day),
    'tickets': dict(ticket_id=req, created_at=stamp, customer_id=req, requester_name=txt,
                    requester_email=txt, subject=txt, body=txt, category=txt, status=txt,
                    csat_rating=opt_whole),
    'nps': dict(response_id=req, responded_on=day, customer_id=req, score=whole),
    'usage': dict(month=month, customer_id=req, seats_licensed=whole, active_users=whole,
                  uses_retainers=txt, uses_milestones=txt),
}

SOURCES = {
    'customers': ('Customers', 'customers/customers.csv'),
    'contacts': ('Contacts', 'customers/contacts.csv'),
    'contracts': ('Contracts', 'customers/contracts.csv'),
    'invoices': ('Invoices', 'finance/invoices.csv'),
    'payments': ('Payments', 'finance/payments.csv'),
    'ar_aging': ('AR aging', 'finance/ar_aging.csv'),
    'opportunities': ('Opportunities', 'sales/opportunities.csv'),
    'tickets': ('Support tickets', 'support/tickets.csv'),
    'nps': ('NPS responses', 'support/nps_responses.csv'),
    'usage': ('Monthly usage', 'product/usage_monthly.csv'),
}


class MissingColumns(ValueError):
    def __init__(self, missing, unknown):
        super().__init__('Missing columns: ' + ', '.join(missing))
        self.missing = missing
        self.unknown = unknown


def parse(text, source, mapping=None):
    """Turn an export into checked rows. Raises MissingColumns or ValueError."""
    mapping = mapping or {}
    fields = FIELDS[source]
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')))
    header = reader.fieldnames or []
    found = {mapping.get(h, h): h for h in header}
    missing = [c for c in fields if c not in found]
    if missing:
        unknown = [h for h in header if mapping.get(h, h) not in fields]
        raise MissingColumns(missing, unknown)
    rows = []
    for n, raw in enumerate(reader, start=2):
        row = {}
        for col, convert in fields.items():
            try:
                row[col] = convert(raw[found[col]] or '')
            except ValueError as e:
                raise ValueError(f'Row {n}: {col} {e}.')
        rows.append(row)
    if not rows:
        raise ValueError('The file has no rows.')
    return rows


# One loader per source, so a live API can replace any of them later.
def load_customers(text, mapping=None): return parse(text, 'customers', mapping)
def load_contacts(text, mapping=None): return parse(text, 'contacts', mapping)
def load_contracts(text, mapping=None): return parse(text, 'contracts', mapping)
def load_invoices(text, mapping=None): return parse(text, 'invoices', mapping)
def load_payments(text, mapping=None): return parse(text, 'payments', mapping)
def load_ar_aging(text, mapping=None): return parse(text, 'ar_aging', mapping)
def load_opportunities(text, mapping=None): return parse(text, 'opportunities', mapping)
def load_tickets(text, mapping=None): return parse(text, 'tickets', mapping)
def load_nps(text, mapping=None): return parse(text, 'nps', mapping)
def load_usage(text, mapping=None): return parse(text, 'usage', mapping)


LOADERS = {s: globals()['load_' + s] for s in SOURCES}

APP_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY, as_of TEXT, filename TEXT);
CREATE TABLE IF NOT EXISTS column_map (source TEXT, file_column TEXT, field TEXT,
    PRIMARY KEY (source, file_column));
CREATE TABLE IF NOT EXISTS pending_upload (source TEXT, as_of TEXT, filename TEXT, content TEXT);
CREATE TABLE IF NOT EXISTS employees (employee_id TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS phrases (phrase TEXT PRIMARY KEY, type TEXT);
CREATE TABLE IF NOT EXISTS status_log (customer_id TEXT, renewal_date TEXT, status TEXT,
    person_id TEXT, on_date TEXT);
CREATE TABLE IF NOT EXISTS dismissals (ticket_id TEXT PRIMARY KEY, person_id TEXT, on_date TEXT);
CREATE TABLE IF NOT EXISTS holds (invoice_id TEXT PRIMARY KEY, payment_id TEXT, customer_id TEXT,
    created_as_of TEXT, cleared_on TEXT, cleared_by TEXT, cleared_how TEXT);
CREATE TABLE IF NOT EXISTS ai_results (ticket_id TEXT PRIMARY KEY, flag TEXT, quote TEXT,
    state TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS minutes (person_id TEXT, customer_id TEXT, minutes INTEGER, kind TEXT,
    catch_up INTEGER, on_date TEXT);
CREATE TABLE IF NOT EXISTS activity (person_id TEXT, customer_id TEXT, action TEXT, on_date TEXT,
    UNIQUE (person_id, customer_id, action, on_date));
"""

# Every threshold lives in the settings table; these are the defaults.
RULES = [
    ('renewal_window_days', '120', 'Renewal window (days)'),
    ('ticket_open_days', '5', 'Ticket open (business days)'),
    ('low_rating', '2', 'Low rating (at or below)'),
    ('data_age_days', '3', 'Data age warning (days)'),
    ('review_by_days', '90', 'Brief reviewed by (days before renewal)'),
    ('offer_by_days', '60', 'Offer agreed by (days before renewal)'),
    ('terms_by_days', '45', 'Terms sent by (days before renewal)'),
    ('usage_low_pct', '40', 'Usage risk: seat use under (%)'),
    ('usage_drop_points', '15', 'Usage risk: down over 3 months (points)'),
    ('act_today_days', '14', 'Act today: renews within (days), with usage risk'),
    ('nps_stale_months', '12', 'NPS stale after (months)'),
    ('prep_target_hours', '4', 'Team prep target (hours a week)'),
    ('catch_up_date', '2026-11-13', 'Catch up behind-schedule renewals by'),
]
PHRASE_TYPES = {'leaving': 'Customer cancelling', 'legal_threat': 'Legal threat',
                'data_leak': 'Data leak'}
SEED_PHRASES = [
    ('notice of termination', 'leaving'), ('terminating', 'leaving'), ('do not renew', 'leaving'),
    ('letter before action', 'legal_threat'), ('counsel', 'legal_threat'),
    ('solicitor', 'legal_threat'), ('legal action', 'legal_threat'),
    ('data protection', 'data_leak'),
]


def connect(path):
    db = sqlite3.connect(path, check_same_thread=False)
    db.row_factory = sqlite3.Row
    return db


def init_db(db):
    """Create tables and, on first run, load the data room and seed the rules."""
    db.executescript(APP_SCHEMA)
    for source, fields in FIELDS.items():
        db.execute(f'CREATE TABLE IF NOT EXISTS {source} ({", ".join(fields)})')
    with db:
        db.executemany('INSERT OR IGNORE INTO settings VALUES (?, ?)',
                       [(k, v) for k, v, _ in RULES] + [('ai_on', '1'), ('rules_as_of', DATA_ROOM_AS_OF)])
        if not setting(db, 'phrases_seeded'):
            db.executemany('INSERT INTO phrases VALUES (?, ?)', SEED_PHRASES)
            db.execute("INSERT INTO settings VALUES ('phrases_seeded', '1')")
        if not db.execute('SELECT 1 FROM employees').fetchone():
            with open(DATA_ROOM / 'people/employees.csv', newline='', encoding='utf-8') as f:
                db.executemany('INSERT INTO employees VALUES (?, ?)',
                               [(r['employee_id'], r['name']) for r in csv.DictReader(f) if not r['end_date']])
    for source, (_, rel) in SOURCES.items():
        if not db.execute('SELECT 1 FROM sources WHERE name = ?', (source,)).fetchone():
            text = (DATA_ROOM / rel).read_text(encoding='utf-8')
            store(db, source, LOADERS[source](text), DATA_ROOM_AS_OF, rel)


def setting(db, key):
    row = db.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
    return row['value'] if row else None


def store(db, source, rows, as_of, filename):
    """Replace a source's rows in one transaction, so a failure leaves the old data in place."""
    cols = list(FIELDS[source])
    with db:
        db.execute(f'DELETE FROM {source}')
        db.executemany(f'INSERT INTO {source} VALUES ({", ".join("?" * len(cols))})',
                       [[r[c] for c in cols] for r in rows])
        db.execute('INSERT OR REPLACE INTO sources VALUES (?, ?, ?)', (source, as_of, filename))


def mapping_for(db, source):
    return {r['file_column']: r['field'] for r in
            db.execute('SELECT file_column, field FROM column_map WHERE source = ?', (source,))}
