"""Run from renewals/: python -m unittest discover tests"""
import csv
import html
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.pop('ANTHROPIC_API_KEY', None)  # tests never call the API

import ai_reader  # noqa: E402
import app as webapp  # noqa: E402
import data  # noqa: E402
import rules  # noqa: E402

NADIA_S, NADIA_U, LUCIA, MARCUS = 'E117', 'E128', 'E104', 'E125'


def csv_text(source, change=None, extra=None):
    """A data room export, optionally with rows changed or added."""
    with open(data.DATA_ROOM / data.SOURCES[source][1], newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        rows, header = list(reader), reader.fieldnames
    for r in rows:
        if change:
            change(r)
    out = io.StringIO()
    w = csv.DictWriter(out, header)
    w.writeheader()
    w.writerows(rows + (extra or []))
    return out.getvalue()


class AppTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.template = os.path.join(cls.dir, 'template.db')
        webapp.setup(cls.template)
        db = data.connect(cls.template)
        with db:  # tests add their own AI results; test_precomputed_results reads the file directly
            db.execute('DELETE FROM ai_results')
        db.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def setUp(self):
        self.path = os.path.join(self.dir, f'{self.id()}.db')
        shutil.copy(self.template, self.path)
        webapp.app.config['DB_PATH'] = self.path
        self.db = data.connect(self.path)
        self.client = webapp.app.test_client()

    def tearDown(self):
        self.db.close()

    def as_person(self, pid):
        self.client.post('/choose', data={'person': pid})

    def account(self, cid):
        return next((a for a in rules.accounts(self.db) if a['id'] == cid), None)

    def upload(self, source, text, as_of='2026-10-31'):
        page = self.client.post('/settings/upload', content_type='multipart/form-data', follow_redirects=True,
                                data={'source': source, 'as_of': as_of, 'file': (io.BytesIO(text.encode()), 'x.csv')})
        return html.unescape(page.get_data(as_text=True))

    # Demo accounts

    def test_demo_accounts(self):
        quill = self.account('C1464')
        self.assertEqual(quill['group'], 'act')
        self.assertEqual(quill['reason'], 'Customer cancelling')
        self.assertEqual(quill['warnings'][0]['ticket']['ticket_id'], 'T880035')
        self.assertEqual(quill['warnings'][0]['how'], 'Matched "notice of termination", "terminating" · phrase list')
        self.assertEqual(quill['source'], 'phrase')
        self.assertTrue(quill['terms_sent'])
        moreau = self.account('C1203')
        self.assertEqual(moreau['reason'], 'Legal threat')
        self.assertEqual(self.account('C1182')['reason'], 'Data leak')
        castellano = self.account('C1188')
        self.assertEqual(castellano['reason'], 'Payment may have arrived')
        self.assertEqual(castellano['problems'][0]['kind'], 'hold')
        glover = self.account('C1316')
        self.assertEqual((glover['group'], glover['reason']), ('act', 'Unpaid invoice, low usage'))
        self.assertEqual(glover['problems'][0]['note'], rules.NO_MATCH)
        self.assertEqual(glover['problems'][0]['facts'], [('Invoice', 'INV-25858'), ('Amount', '$9,600'), ('Overdue', '18 days')])
        self.as_person(LUCIA)
        page = self.client.get('/?am=all&c=C1316').get_data(as_text=True)
        self.assertIn('Larger account', page)
        self.assertIn('Book a call before sending terms.', page)

    def test_warning_source_ai_before_phrase(self):
        quote = 'Unless we receive a substantive response with a proposed remedy within 14 days, ' \
                'counsel has been instructed to commence proceedings without further notice.'
        haddad = "The partners have decided not to continue after this term and I'd like to make sure we give " \
                 "the right amount of notice."
        for tid, flag, q in (('T880818', 'legal_threat', quote), ('T881000', 'leaving', haddad)):
            ai_reader.save(self.db, tid, flag, q, 'read', '')
        moreau, haddad = self.account('C1203'), self.account('C1009')
        self.assertEqual(moreau['source'], 'ai')
        self.assertEqual(moreau['warnings'][0]['how'], 'Found by AI · also matched "counsel", "letter before action"')
        self.assertEqual((haddad['source'], haddad['group'], haddad['reason']), ('ai', 'act', 'Customer cancelling'))
        self.assertEqual(haddad['warnings'][0]['how'], 'Found by AI')
        self.as_person(LUCIA)
        page = self.client.get('/?am=all&c=C1009').get_data(as_text=True)
        self.assertIn('class="qr sel red"', page)
        self.assertIn('class="qr  yel"', page)

    def test_open_ticket_backstop_catches_moreau_with_warnings_off(self):
        with self.db:
            self.db.execute("UPDATE settings SET value = '0' WHERE key = 'ai_on'")
            self.db.execute('DELETE FROM phrases')
        moreau = self.account('C1203')
        self.assertEqual(moreau['warnings'], [])
        self.assertEqual(moreau['reason'], 'Ticket open 22 business days')

    def test_am_filter_uses_id_not_first_name(self):
        self.as_person(NADIA_S)
        page = self.client.get('/').get_data(as_text=True)
        mine = {a['name'] for a in rules.accounts(self.db) if a['am_id'] == NADIA_S}
        theirs = {a['name'] for a in rules.accounts(self.db) if a['am_id'] == NADIA_U}
        self.assertTrue(mine and theirs)
        self.assertIn(f'<option value="{NADIA_S}" selected>', page)
        self.assertTrue(all(n.replace('&', '&amp;') in page for n in list(mine)[:5]))
        self.assertFalse(any(f'<div class="nm">{n}</div>'.replace('&', '&amp;') in page for n in theirs))

    # AI reader

    def test_reader_redacts_and_checks_quotes(self):
        ticket = {'ticket_id': 'T1', 'requester_name': 'Ada Lovelace', 'requester_email': 'ada@firm.example',
                  'subject': 'Leaving', 'body': 'Hi, Ada here (ada@firm.example). We are terminating our contract.\n\nAda'}
        sent = []

        def fake(text):
            sent.append(text)
            return {'flag': 'leaving', 'quote': 'We are terminating our contract.'}
        self.assertEqual(ai_reader.read_ticket(ticket, fake)[:3], ('leaving', 'We are terminating our contract.', 'read'))
        self.assertNotIn('Ada', sent[0])
        self.assertNotIn('ada@firm.example', sent[0])

        with self.assertLogs('ai_reader', 'WARNING'):
            invented = ai_reader.read_ticket(ticket, lambda text: {'flag': 'leaving', 'quote': 'We are leaving you.'})
        self.assertEqual(invented[:3], ('none', '', 'read'))
        self.assertTrue(invented[3].startswith('Quote check failed'))

    def test_reader_retries_once_then_marks_not_read(self):
        ticket = {'ticket_id': 'T1', 'requester_name': '', 'subject': 's', 'body': 'b'}
        calls = []

        def flaky(text):
            calls.append(1)
            if len(calls) == 1:
                raise OSError('timeout')
            return {'flag': 'none', 'quote': ''}
        with mock.patch.object(ai_reader.time, 'sleep'):
            self.assertEqual(ai_reader.read_ticket(ticket, flaky)[2], 'read')
            calls.clear()
            with self.assertLogs('ai_reader', 'WARNING'):
                self.assertEqual(ai_reader.read_ticket(ticket, lambda t: calls.append(1) or 1 / 0)[2], 'not_read')
        self.assertEqual(len(calls), 2)

    @unittest.skipUnless(ai_reader.RESULTS_FILE.exists(), 'no precomputed ai_results.json yet')
    def test_precomputed_results(self):
        saved = json.loads(ai_reader.RESULTS_FILE.read_text())
        texts = {t['ticket_id']: ai_reader.redact(dict(t)) for t in self.db.execute('SELECT * FROM tickets')}
        self.assertEqual(len(saved), len(texts))
        for tid, r in saved.items():
            if r['flag'] != 'none':
                self.assertIn(ai_reader.squash(r['quote']), ai_reader.squash(texts[tid]), tid)
        caught = [t for t in ai_reader.KNOWN_CASES if saved[t]['flag'] != 'none']
        others = [t for t, r in saved.items() if r['flag'] != 'none' and t not in ai_reader.KNOWN_CASES]
        print(f'\nAI caught {len(caught)} of {len(ai_reader.KNOWN_CASES)} known cases; other flags: {others}')

    # Payment hold

    def test_hold_never_clears_from_older_data(self):
        self.as_person(LUCIA)

        def applied(r):
            if r['payment_id'] == 'PAY-65806':
                r['applied_date'], r['invoice_id'] = '2026-11-01', 'INV-25845'
        for older_or_same in ('2026-10-28', '2026-10-31'):
            self.upload('payments', csv_text('payments', applied), as_of=older_or_same)
            self.assertEqual(self.account('C1188')['problems'][0]['kind'], 'hold', older_or_same)
        self.upload('payments', csv_text('payments', applied), as_of='2026-11-02')
        castellano = self.account('C1188')
        self.assertEqual([p for p in castellano['problems'] if p['kind'] in ('hold', 'unpaid')], [])
        self.assertIn('paid', castellano['fine'][0])

    def test_receipt_citing_an_invoice_matches_only_by_memo(self):
        def cite_other(r):
            if r['payment_id'] == 'PAY-65806':
                r['memo'] = 'INV-99999'
        with self.db:
            self.db.execute('DELETE FROM holds')
        data.store(self.db, 'payments', data.load_payments(csv_text('payments', cite_other)), '2026-10-31', 'x')
        rules.refresh_holds(self.db)
        self.assertEqual(self.account('C1188')['problems'][0]['kind'], 'unpaid')

    # Data age

    def test_amber_banner_when_data_is_stale(self):
        self.as_person(NADIA_S)
        banner = "Don't chase any payment until a newer export is uploaded."
        self.assertNotIn(banner, self.client.get('/').get_data(as_text=True))
        with self.db:
            self.db.execute("UPDATE sources SET as_of = '2026-10-26' WHERE name = 'payments'")
        page = self.client.get('/').get_data(as_text=True)
        self.assertIn(banner, page)
        self.assertIn('Payments data is 5 days old (26 Oct)', page)

    # Uploads

    def test_renamed_column_triggers_mapping(self):
        self.as_person(LUCIA)
        renamed = csv_text('customers').replace('renewal_date', 'renews_on', 1)
        page = self.upload('customers', renamed)
        self.assertIn('Missing columns: renewal_date', page)
        self.assertIn('name="map_renewal_date"', page)
        self.assertIsNotNone(self.db.execute('SELECT 1 FROM pending_upload').fetchone())
        self.client.post('/settings/mapping', data={'map_renewal_date': 'renews_on'})
        self.assertEqual(data.mapping_for(self.db, 'customers'), {'renews_on': 'renewal_date'})
        self.assertIsNone(self.db.execute('SELECT 1 FROM pending_upload').fetchone())
        # The saved mapping applies to the next upload without asking again.
        page = self.upload('customers', renamed, as_of='2026-11-01')
        self.assertIn('Loaded 508 rows into Customers, as of 1 Nov', page)

    def test_failed_upload_never_replaces_data(self):
        self.as_person(LUCIA)
        before = self.db.execute('SELECT count(*), sum(amount) FROM payments').fetchone()[:]

        def broken(r):
            if r['payment_id'] == 'PAY-60002':
                r['amount'] = 'twelve'
        page = self.upload('payments', csv_text('payments', broken), as_of='2026-11-02')
        self.assertIn('Upload failed. Row 3: amount is "twelve", expected an amount. Nothing was changed.', page)
        page = self.upload('payments', 'payment_id,amount\nPAY-1,5\n', as_of='2026-11-02')
        self.assertIn('Upload failed. Missing columns: received_date', page)
        self.assertEqual(self.db.execute('SELECT count(*), sum(amount) FROM payments').fetchone()[:], before)
        self.assertEqual(rules.as_of_dates(self.db)['payments'], '2026-10-31')

    # Not relevant

    def test_not_relevant_survives_reupload_and_undo_restores(self):
        self.as_person(NADIA_S)
        self.client.post('/dismiss', data={'ticket_id': 'T880035', 'customer_id': 'C1464', 'next': '/'})
        quill = self.account('C1464')
        self.assertEqual(quill['warnings'], [])
        self.assertNotEqual(quill['group'], 'act')
        nadia = next(r for r in rules.weekly(self.db)['rows'] if r['id'] == NADIA_S)
        self.assertEqual(nadia['not_relevant'], 1)

        new_ticket = {'ticket_id': 'T990001', 'created_at': '2026-10-31 09:00', 'customer_id': 'C1464',
                      'customer_name': 'Quill & Corbin LLP', 'requester_name': 'X Y', 'requester_email': 'x@y.example',
                      'channel': 'email', 'subject': 'Renewal', 'body': 'Please do not renew our plan.',
                      'category': '', 'priority': '', 'assignee': '', 'first_response_at': '', 'status': 'open',
                      'resolved_at': '', 'csat_rating': ''}
        self.as_person(LUCIA)
        self.upload('tickets', csv_text('tickets', extra=[new_ticket]))
        quill = self.account('C1464')
        self.assertEqual([w['ticket']['ticket_id'] for w in quill['warnings']], ['T990001'])
        self.assertEqual(next(t for t in quill['tickets'] if t['ticket_id'] == 'T880035')['dismissed']['by'],
                         'Nadia Sinclair')

        self.client.post('/undo', data={'ticket_id': 'T880035', 'customer_id': 'C1464', 'next': '/'})
        quill = self.account('C1464')
        self.assertEqual([w['ticket']['ticket_id'] for w in quill['warnings']], ['T880035', 'T990001'])

    # Roles

    def test_only_rule_owner_sees_settings(self):
        for pid in (NADIA_S, MARCUS):
            self.as_person(pid)
            page = self.client.get('/settings').get_data(as_text=True)
            self.assertIn('Settings are for the rule owner.', page)
            self.assertNotIn('Phrase list', page)
            self.assertEqual(self.client.post('/settings/thresholds', data={}).status_code, 403)
            self.assertEqual(self.client.get('/settings/rules.csv').status_code, 403)
        self.as_person(LUCIA)
        self.assertIn('Phrase list', self.client.get('/settings').get_data(as_text=True))

    def test_only_finance_confirms_a_hold(self):
        for pid in (NADIA_S, LUCIA):
            self.as_person(pid)
            page = self.client.get('/?am=all&c=C1188').get_data(as_text=True)
            self.assertNotIn('Confirm payment', page)
            self.assertIn("Waiting for Marcus Bell (finance) to confirm. Don't chase.", page)
            self.assertEqual(self.client.post('/hold/confirm', data={'invoice_id': 'INV-25845'}).status_code, 403)
        self.as_person(MARCUS)
        self.assertIn('Confirm payment', self.client.get('/?am=all&c=C1188').get_data(as_text=True))
        self.client.post('/hold/confirm', data={'invoice_id': 'INV-25845', 'next': '/'})
        self.assertIn('confirmed by Marcus Bell, 31 Oct', self.account('C1188')['fine'][0])

    def test_theme_switch_remembers_choice(self):
        self.as_person(NADIA_S)
        self.assertNotIn('data-theme', self.client.get('/weekly').get_data(as_text=True))
        self.client.post('/theme', data={'theme': 'dark', 'next': '/weekly'})
        self.assertIn('<html lang="en" data-theme="dark">', self.client.get('/weekly').get_data(as_text=True))
        self.client.post('/theme', data={'theme': 'light', 'next': '/weekly'})
        self.assertIn('<html lang="en" data-theme="light">', self.client.get('/weekly').get_data(as_text=True))

    # Status, email, minutes

    def test_status_change_records_person_and_moves_to_done(self):
        self.as_person(NADIA_S)
        self.client.post('/status', data={'customer_id': 'C1464', 'status': 'Renewed', 'next': '/'})
        quill = self.account('C1464')
        self.assertEqual((quill['status'], quill['status_by'], quill['group']), ('Renewed', 'Nadia Sinclair', 'done'))

    def test_email_drops_two_week_promise(self):
        glover, quill = self.account('C1316'), self.account('C1464')
        for a in (glover, quill):
            self.assertNotIn('two weeks', rules.draft_email(a))
            self.assertIn('Your invoice will be issued on the renewal date.', rules.draft_email(a))
        self.assertIn('book a call', rules.draft_email(glover))
        self.assertIn('just reply to this email', rules.draft_email(quill))

    def test_minutes_feed_weekly(self):
        self.as_person(LUCIA)
        self.client.post('/minutes', data={'customer_id': 'C1188', 'minutes': '30', 'kind': 'Rule upkeep', 'next': '/'})
        self.as_person(NADIA_S)
        self.client.post('/minutes', data={'customer_id': 'C1464', 'minutes': '20', 'kind': 'Prep', 'next': '/'})
        self.client.post('/minutes', data={'customer_id': 'C1464', 'minutes': '15', 'kind': 'Rescue', 'next': '/'})
        w = rules.weekly(self.db)
        self.assertEqual((w['prep'], w['rescue'], w['using']), (50, 15, 1))
        lucia = next(r for r in w['rows'] if r['id'] == LUCIA)
        self.assertEqual(lucia['upkeep'], 30)


if __name__ == '__main__':
    unittest.main()
