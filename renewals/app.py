"""Ledgerline renewal preparation app. Run: python app.py"""
import csv
import io
import os
from datetime import date

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for

import ai_reader
import data
import rules
from rules import TODAY

app = Flask(__name__)
app.config['DB_PATH'] = data.DB_PATH
app.secret_key = os.environ.get('SECRET_KEY', 'local-demo-only')
app.jinja_env.filters.update(usd=rules.usd, usd_k=rules.usd_k, short=rules.short, long=rules.long)
GROUPS = [('act', 'Act today'), ('behind', None), ('ok', 'On schedule'), ('done', 'Done')]
KINDS = ['Prep', 'Rescue', 'Rule upkeep']


def setup(path):
    db = data.connect(path)
    data.init_db(db)
    ai_reader.load_saved(db)
    rules.refresh_holds(db)
    db.close()
    ai_reader.start(path)


def get_db():
    if 'db' not in g:
        g.db = data.connect(app.config['DB_PATH'])
    return g.db


@app.teardown_appcontext
def close_db(_):
    db = g.pop('db', None)
    if db:
        db.close()


@app.before_request
def load_person():
    pid = session.get('person')
    g.person = next((p for p in rules.people(get_db()) if p['id'] == pid), None) if pid else None
    if not g.person and request.endpoint not in ('choose', 'static'):
        return redirect(url_for('choose'))


def require(role):
    if g.person['role'] != role:
        abort(403)


def record(customer_id, action):
    """Every logged action records the chosen person."""
    with get_db() as db:
        db.execute('INSERT OR IGNORE INTO activity VALUES (?, ?, ?, ?)',
                   (g.person['id'], customer_id, action, TODAY.isoformat()))


def back(**extra):
    target = request.form.get('next', '/')
    if not target.startswith('/') or target.startswith('//'):
        target = '/'
    if extra:
        target += ('&' if '?' in target else '?') + '&'.join(f'{k}={v}' for k, v in extra.items())
    return redirect(target)


def set_rules_as_of(db):
    db.execute("UPDATE settings SET value = ? WHERE key = 'rules_as_of'", (TODAY.isoformat(),))


@app.route('/choose', methods=['GET', 'POST'])
def choose():
    if request.method == 'POST':
        session['person'] = request.form['person']
        return back() if request.form.get('next') else redirect(url_for('renewals'))
    return render_template('choose.html', people=rules.people(get_db()), roles=rules.ROLES)


@app.post('/theme')
def set_theme():
    if request.form.get('theme') in ('light', 'dark'):
        session['theme'] = request.form['theme']
    return back()


@app.get('/')
def renewals():
    db = get_db()
    everyone = rules.accounts(db)
    ams = [p for p in rules.people(db) if p['role'] == 'Account manager']
    am = request.args.get('am') or (g.person['id'] if g.person['role'] == 'Account manager' else 'all')
    shown = [a for a in everyone if am == 'all' or a['am_id'] == am]
    groups = {key: sorted((a for a in shown if a['group'] == key), key=lambda a: (a['days'], a['name']))
              for key, _ in GROUPS}
    ordered = [a for key, _ in GROUPS for a in groups[key]]
    picked = request.args.get('c')
    a = next((x for x in ordered if x['id'] == picked), ordered[0] if ordered else None)
    if a and picked == a['id']:
        record(a['id'], 'opened brief')
    S = rules.rules(db)
    titles = dict(GROUPS, behind=f"Behind schedule: catch up by {rules.short(S['catch_up_date'])}")
    as_of = rules.as_of_dates(db)
    return render_template(
        'renewals.html', a=a, am=am, ams=ams, groups=groups, titles=titles, shown=shown,
        here=url_for('renewals', am=am, c=a['id']) if a else url_for('renewals', am=am),
        stale=[(data.SOURCES[s][0], d, (TODAY - date.fromisoformat(d)).days) for s, d in rules.stale_sources(db, S)],
        data_as_of=min(as_of.values()), email=rules.draft_email(a) if a else '',
        statuses=rules.STATUSES, kinds=KINDS, plans=list(rules.PRICING), open=request.args.get('open'))


def find_account(customer_id):
    a = next((x for x in rules.accounts(get_db()) if x['id'] == customer_id), None)
    if not a:
        abort(404)
    return a


@app.post('/status')
def set_status():
    a = find_account(request.form['customer_id'])
    status = request.form['status']
    if status not in rules.STATUSES:
        abort(400)
    with get_db() as db:
        db.execute('INSERT INTO status_log VALUES (?, ?, ?, ?, ?)',
                   (a['id'], a['renewal'], status, g.person['id'], TODAY.isoformat()))
    record(a['id'], 'set status')
    flash(f'Status set to {status}.')
    return back()


@app.post('/dismiss')
def dismiss():
    with get_db() as db:
        db.execute('INSERT OR REPLACE INTO dismissals VALUES (?, ?, ?)',
                   (request.form['ticket_id'], g.person['id'], TODAY.isoformat()))
    record(request.form['customer_id'], 'not relevant')
    flash('Warning dismissed. It stays under All tickets with an Undo link.')
    return back()


@app.post('/undo')
def undo():
    with get_db() as db:
        db.execute('DELETE FROM dismissals WHERE ticket_id = ?', (request.form['ticket_id'],))
    record(request.form['customer_id'], 'undo not relevant')
    return back(open='tickets')


@app.post('/hold/confirm')
def confirm_hold():
    require('Finance')
    with get_db() as db:
        row = db.execute('SELECT customer_id FROM holds WHERE invoice_id = ? AND cleared_on IS NULL',
                         (request.form['invoice_id'],)).fetchone()
        if not row:
            abort(404)
        db.execute("UPDATE holds SET cleared_on = ?, cleared_by = ?, cleared_how = 'confirmed' WHERE invoice_id = ?",
                   (TODAY.isoformat(), g.person['id'], request.form['invoice_id']))
    record(row['customer_id'], 'confirmed payment')
    flash('Payment confirmed. The hold is cleared.')
    return back()


@app.post('/minutes')
def log_minutes():
    a = find_account(request.form['customer_id'])
    kind = request.form.get('kind')
    try:
        minutes = int(request.form.get('minutes', ''))
    except ValueError:
        minutes = 0
    if minutes < 1 or kind not in KINDS:
        flash('Enter the minutes first.', 'minutes-error')
        return back(open='minutes')
    with get_db() as db:
        db.execute('INSERT INTO minutes VALUES (?, ?, ?, ?, ?, ?)',
                   (g.person['id'], a['id'], minutes, kind, int(a['catch_up']), TODAY.isoformat()))
    record(a['id'], 'logged minutes')
    flash(f"Logged {minutes} min of {kind.lower()} for {g.person['name']}.", 'minutes')
    return back(open='minutes')


@app.get('/weekly')
def weekly():
    return render_template('weekly.html', w=rules.weekly(get_db()))


@app.get('/settings')
def settings():
    if g.person['role'] != 'Rule owner':
        owner = next(p for p in rules.people(get_db()) if p['role'] == 'Rule owner')
        return render_template('settings.html', allowed=False, owner=owner)
    db = get_db()
    S = rules.rules(db)
    as_of = rules.as_of_dates(db)
    pending = db.execute('SELECT * FROM pending_upload').fetchone()
    missing = unknown = []
    if pending:
        try:
            data.parse(pending['content'], pending['source'], data.mapping_for(db, pending['source']))
        except data.MissingColumns as e:
            missing, unknown = e.missing, e.unknown
        except ValueError:
            pass
    stale = dict(rules.stale_sources(db, S))
    window = ai_reader.window_tickets(db, unread_only=False)
    read = {r['ticket_id'] for r in db.execute("SELECT ticket_id FROM ai_results WHERE state = 'read'")}
    return render_template(
        'settings.html', allowed=True, S=S, rule_rows=data.RULES, sources=data.SOURCES, as_of=as_of, stale=stale,
        pending=pending, missing=missing, unknown=unknown, phrases=db.execute('SELECT * FROM phrases ORDER BY phrase'),
        types=data.PHRASE_TYPES, key_set=bool(ai_reader.api_key()), saved=ai_reader.RESULTS_FILE.exists(),
        read_count=len(read), unread=sum(t['ticket_id'] not in read for t in window),
        rules_as_of=data.setting(db, 'rules_as_of'), today=TODAY.isoformat())


@app.post('/settings/ai')
def settings_ai():
    require('Rule owner')
    with get_db() as db:
        db.execute("UPDATE settings SET value = ? WHERE key = 'ai_on'", ('1' if request.form.get('ai_on') else '0',))
    record('', 'switched AI')
    ai_reader.start(app.config['DB_PATH'])
    return redirect(url_for('settings'))


@app.post('/settings/thresholds')
def settings_thresholds():
    require('Rule owner')
    values = {}
    for key, _, label in data.RULES:
        raw = request.form.get(key, '').strip()
        try:
            values[key] = date.fromisoformat(raw).isoformat() if key == 'catch_up_date' else str(int(raw))
            if key != 'catch_up_date' and int(raw) < 1:
                raise ValueError
        except ValueError:
            flash(f'{label}: "{raw}" is not valid. Nothing was changed.', 'error')
            return redirect(url_for('settings'))
    with get_db() as db:
        db.executemany('UPDATE settings SET value = ? WHERE key = ?', [(v, k) for k, v in values.items()])
        set_rules_as_of(db)
    record('', 'changed thresholds')
    ai_reader.start(app.config['DB_PATH'])
    flash('Thresholds saved.')
    return redirect(url_for('settings'))


@app.post('/settings/phrases/add')
def add_phrase():
    require('Rule owner')
    phrase = ' '.join(request.form.get('phrase', '').lower().split())
    kind = request.form.get('type')
    if not phrase or kind not in data.PHRASE_TYPES:
        flash('Type a phrase first.', 'error')
        return redirect(url_for('settings'))
    with get_db() as db:
        db.execute('INSERT OR REPLACE INTO phrases VALUES (?, ?)', (phrase, kind))
        set_rules_as_of(db)
    record('', 'added phrase')
    return redirect(url_for('settings'))


@app.post('/settings/phrases/remove')
def remove_phrase():
    require('Rule owner')
    with get_db() as db:
        db.execute('DELETE FROM phrases WHERE phrase = ?', (request.form['phrase'],))
        set_rules_as_of(db)
    record('', 'removed phrase')
    return redirect(url_for('settings'))


def finish_upload(db, source, rows, as_of, filename):
    data.store(db, source, rows, as_of, filename)
    rules.refresh_holds(db)
    record('', f'uploaded {source}')
    ai_reader.start(app.config['DB_PATH'])
    flash(f'Loaded {len(rows)} rows into {data.SOURCES[source][0]}, as of {rules.short(as_of)}.')


@app.post('/settings/upload')
def upload():
    require('Rule owner')
    db = get_db()
    source, file = request.form.get('source'), request.files.get('file')
    try:
        if source not in data.SOURCES or not file or not file.filename:
            raise ValueError('Choose a source and a CSV file.')
        as_of = date.fromisoformat(request.form.get('as_of', '')).isoformat()
        text = file.read().decode('utf-8-sig')
        rows = data.LOADERS[source](text, data.mapping_for(db, source))
    except data.MissingColumns as e:
        if not e.unknown:
            flash(f'Upload failed. {e}. Nothing was changed.', 'error')
            return redirect(url_for('settings'))
        with db:
            db.execute('DELETE FROM pending_upload')
            db.execute('INSERT INTO pending_upload VALUES (?, ?, ?, ?)', (source, as_of, file.filename, text))
        flash(f'{e}. If a column was renamed, match it below. Nothing has changed yet.', 'error')
        return redirect(url_for('settings'))
    except (ValueError, UnicodeDecodeError) as e:
        flash(f'Upload failed. {e} Nothing was changed.', 'error')
        return redirect(url_for('settings'))
    finish_upload(db, source, rows, as_of, file.filename)
    return redirect(url_for('settings'))


@app.post('/settings/mapping')
def save_mapping():
    require('Rule owner')
    db = get_db()
    pending = db.execute('SELECT * FROM pending_upload').fetchone()
    if not pending:
        return redirect(url_for('settings'))
    source = pending['source']
    chosen = {request.form[k]: k[4:] for k in request.form if k.startswith('map_') and request.form[k]}
    mapping = {**data.mapping_for(db, source), **chosen}
    with db:
        db.execute('DELETE FROM pending_upload')
    try:
        rows = data.LOADERS[source](pending['content'], mapping)
    except ValueError as e:
        flash(f'Upload failed. {e} Nothing was changed.', 'error')
        return redirect(url_for('settings'))
    with db:
        db.executemany('INSERT OR REPLACE INTO column_map VALUES (?, ?, ?)',
                       [(source, col, field) for col, field in chosen.items()])
    finish_upload(db, source, rows, pending['as_of'], pending['filename'])
    return redirect(url_for('settings'))


@app.get('/settings/rules.csv')
def rules_file():
    require('Rule owner')
    db = get_db()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(['kind', 'name', 'value'])
    w.writerow(['rules_as_of', 'rules_as_of', data.setting(db, 'rules_as_of')])
    for key, _, _ in data.RULES:
        w.writerow(['rule', key, data.setting(db, key)])
    for p in db.execute('SELECT * FROM phrases ORDER BY phrase'):
        w.writerow(['phrase', p['phrase'], p['type']])
    name = f"rules_{data.setting(db, 'rules_as_of')}.csv"
    return Response(out.getvalue(), mimetype='text/csv',
                    headers={'Content-Disposition': f'attachment; filename={name}'})


if __name__ == '__main__':
    setup(app.config['DB_PATH'])
    app.run(port=8004)
