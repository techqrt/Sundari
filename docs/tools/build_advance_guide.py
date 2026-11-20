#!/usr/bin/env python3
"""Guide for ONE change: the 20% advance (partial) payment. Same look as the other guides, old behaviour next to new.

    venv/bin/python manage.py test tests.collect_advance_examples      # records the real calls (once)
    venv/bin/python docs/tools/build_advance_guide.py

Outputs docs/sundari-advance-payment-guide.html (a plain file; nothing is published).
"""
import json
import os
import re
from datetime import date

import build_round_guide as G

HERE = G.HERE
G.CALLS = json.load(open(os.path.join(HERE, 'advance_examples.json'), encoding='utf-8'))   # this guide's own recorded calls


def find(method, path, status=None, **request):
    """The recorded call whose request contains every given key/value."""
    for c in G.calls(method, path, status):
        body = c.get('request') or {}
        if all(body.get(k) == v for k, v in request.items()):
            return c
    raise SystemExit(f'no recorded call: {method} {path} {status} {request}')


def nth(method, path, status, n):
    return G.calls(method, path, status)[n]


def booking_view(call, booking_id, keep=('bookingId', 'statusId', 'totalAmount', 'paymentStatus', 'paymentSummary')):
    """A list or detail response cut down to the fields this guide is about."""
    data = call['body']['data']
    items = data['data'] if 'data' in data else [data]
    items = [{k: v for k, v in b.items() if k in keep} for b in items if b['bookingId'] == booking_id]
    shown = {'data': items} if 'data' in data else items[0]
    return {**call, 'body': {**call['body'], 'data': shown}}


SUMMARY_FIELDS = [
    ('totalAmount', 'string', 'always', 'The booking total, e.g. <code>"1500.00"</code>.'),
    ('paymentOption', 'string', 'always', '<code>full</code> or <code>advance</code>.'),
    ('advanceAmount', 'string | null', 'always', 'What is paid online now. <code>null</code> on a full booking.'),
    ('paidAmount', 'string', 'always', 'Money settled so far (online payments, coins, and a balance the artist confirmed as received).'),
    ('balanceDue', 'string', 'always', 'What is still to pay: <code>total − paidAmount</code>. <code>0.00</code> once everything is settled.'),
    ('balanceStatus', 'string | null', 'always', '<code>null</code> until the artist answers, then <code>received</code> or <code>not_received</code>. It reads <code>received</code> whenever an advance booking has nothing left to pay.'),
]


def create_card():
    full = find('POST', '/customers/bookings/create/', 201, payment_option='full')
    adv = find('POST', '/customers/bookings/create/', 201, payment_option='advance')
    return G.card(
        'POST', '/customers/bookings/create/',
        'One new optional field, <code>payment_option</code>, and three new fields in the response. Leave the field out and the booking is created exactly as before.',
        'Customer', 'changed',
        G.before_now([
            ('Choosing how to pay', 'Not possible: every booking is paid in full (or with the old partial <code>amount</code> at the payment step)', 'Send <code>payment_option: "advance"</code> to pay 20% online now and the rest to the artist after the service'),
            ('Request without <code>payment_option</code>', 'A full booking', 'The same: <code>full</code> is the default, so an old app keeps working'),
            ('Response', '<code>booking_id</code>, <code>total_amount</code>, <code>travel_fee</code>', 'The same, plus <code>paymentOption</code>, <code>advanceAmount</code>, <code>balanceAmount</code>'),
            ('Advance on a very small booking', '—', '400 <em>The advance payment option is not available for this booking amount; pay in full instead</em>. Hide the choice when <code>advanceAmount</code> would be under ₹1 or the whole total')])
        + G.h4('New request field <small>all the other fields are unchanged</small>')
        + G.fields([('payment_option', 'string', 'optional', '<code>full</code> (default) or <code>advance</code>. The choice is made here, when the booking is created, and cannot be changed later.')])
        + G.h4('New response fields')
        + G.fields([('paymentOption', 'string', 'always', '<code>full</code> or <code>advance</code>.'),
                    ('advanceAmount', 'string | null', 'always', 'The advance to pay now (20% of the total by default, rounded to the paisa). <code>null</code> on a full booking.'),
                    ('balanceAmount', 'string | null', 'always', 'The rest, handed to the artist after the service. <code>null</code> on a full booking.')])
        + G.req_sample(adv, title='Request · advance') + G.resp_sample(adv, title='Response · 201, advance booking', open_=True)
        + G.resp_sample(full, title='Response · 201, a full booking (no <code>payment_option</code> sent, or <code>full</code>)',
                        note='The new fields are present but <code>null</code>, so the app can read them without checking the option first.')
        + G.callout('Do not work out 20% in the app. Show <code>advanceAmount</code> and <code>balanceAmount</code> from this response: the server rounds and the percentage is a setting that can change.'))


def initiate_card():
    wrong = find('POST', '/customers/payments/initiate/', 400, amount='1500.00')
    advance = nth('POST', '/customers/payments/initiate/', 201, 0)
    already = nth('POST', '/customers/payments/initiate/', 400, 1)
    balance = find('POST', '/customers/payments/initiate/', 201, payment_type='balance')
    return G.card(
        'POST', '/customers/payments/initiate/',
        'For an advance booking the server decides what to charge. The request body does not change; only these bookings are treated differently.',
        'Customer', 'changed',
        G.before_now([
            ('Pay a full booking', 'Charges the total (or the partial <code>amount</code> an old app sends)', 'The same, nothing changes'),
            ('Pay an advance booking (no <code>amount</code>)', '—', 'Charges the advance only (₹300 of ₹1500) and the order is <code>payment_type: advance</code>'),
            ('Advance booking with a different <code>amount</code>', '—', '400 <em>This is an advance-payment booking: the amount to pay now is set by the server</em>. Do not send <code>amount</code> for these'),
            ('Pay again after the advance is paid (resend, double tap)', '—', '400 <em>The advance for this booking is already paid…</em>. It never opens a second order by accident'),
            ('Customer wants to pay the rest online', '—', 'Send <code>payment_type: "balance"</code>. The order is for what is still due (₹1200)')])
        + G.h4('Request body <small>application/json (unchanged)</small>')
        + G.fields([('booking_id', 'integer', 'required', 'The booking to pay.'),
                    ('payment_type', 'string', 'optional', '<code>full</code> (default), <code>advance</code> or <code>balance</code>. For an advance booking leave it out for the advance; send <code>balance</code> only to pay the rest online after the advance.'),
                    ('amount', 'string', 'optional', 'Do not send for an advance booking. A full booking still accepts the old partial amount.'),
                    ('redemption_tier_id', 'integer', 'optional', 'Unchanged.')])
        + G.req_sample(advance, title='Request · pay the advance (no amount)') + G.resp_sample(advance, title='Response · 201, the order is for ₹300 (30000 paise)', open_=True,
                                                                                               note='<code>amount</code> is in paise, as always. Open the Razorpay checkout with it and then call <code>/customers/payments/verify/</code> as before.')
        + G.req_sample(wrong, title='Request · a different amount') + G.resp_sample(wrong, title='Response · 400 refused')
        + G.req_sample(already, title='Request · again after the advance is paid (same body as the first call)') + G.resp_sample(already, title='Response · 400 refused')
        + G.req_sample(balance, title='Request · pay the rest online') + G.resp_sample(balance, title='Response · 201, the order is for ₹1200 (120000 paise)')
        + G.callout('<code>/customers/payments/verify/</code> and the Razorpay webhook are unchanged. After the advance is verified the booking is <b>confirmable</b>: the artist can accept it without waiting for the rest.'))


def group_card():
    group = find('POST', '/customers/payments/initiate_group/', 400)
    return G.card(
        'POST', '/customers/payments/initiate_group/',
        'A multi-booking checkout refuses an advance booking. Pay it with <code>/customers/payments/initiate/</code> on its own.',
        'Customer', 'changed',
        G.before_now([('A group that contains an advance booking', '—', '400 <em>Booking #N: An advance-payment booking has to be paid on its own, not in a multi-booking checkout</em>. Nothing is charged'),
                      ('A group of full bookings', 'Works', 'The same')])
        + G.req_sample(group) + G.resp_sample(group, title='Response · 400 refused', open_=True)
        + G.callout('In the cart, take advance bookings out of the group checkout and pay them one by one.'))


def booking_reads_card(method, path, who, call, booking_id, extra='', sample_title='Response · an advance booking after the advance is paid'):
    return G.card(
        method, path,
        'Every booking now carries <code>paymentSummary</code>, and <code>paymentStatus</code> has a fourth value, <code>partially_paid</code>. Nothing else in the booking changes.',
        who, 'changed',
        G.before_now([
            ('<code>paymentStatus</code>', '<code>paid</code> · <code>unpaid</code> · <code>refunded</code>', 'Also <code>partially_paid</code>: an advance booking whose advance is paid and whose rest is not settled yet. An old app that does not know the word must show it as <em>Partly paid</em> instead of failing'),
            ('<code>paymentSummary</code>', 'Not there', 'New object on every booking (full ones too), see the table below'),
            ('<code>statusLabel</code>', '<em>Completed and Payment Received</em> only when <code>paymentStatus</code> is <code>paid</code>', 'The same rule. A completed booking whose rest was answered No reads just <em>Completed</em>'),
            ('List filter <code>paymentStatus=paid</code>', 'Bookings with money held', 'The same, so partly paid bookings are included. Add <code>partially_paid</code> to the filter to find only those')])
        + G.h4('New field <code>paymentSummary</code>')
        + G.fields(SUMMARY_FIELDS) + extra
        + G.resp_sample(booking_view(call, booking_id), title=sample_title, open_=True,
                        note='Cut down to the fields that matter here; the booking has all its usual fields.'))


def confirm_card():
    no = nth('PUT', '/artists/bookings/balance/confirm/', 200, 0)
    yes = nth('PUT', '/artists/bookings/balance/confirm/', 200, 2)
    not_applicable = find('PUT', '/artists/bookings/balance/confirm/', 400, received=True)
    final = nth('PUT', '/artists/bookings/balance/confirm/', 400, 1)
    return G.card(
        'PUT', '/artists/bookings/balance/confirm/',
        'At the end of the service the artist says whether the rest of an advance booking was received in cash. This is the Yes / No tick. The service cannot be completed until it is answered; either answer lets it complete.',
        'Artist', 'new',
        G.fields([('booking_id', 'integer', 'required', 'An advance booking of this artist that is <code>in_progress</code>.'),
                  ('received', 'boolean', 'required', '<code>true</code> = Yes, the artist received the rest. <code>false</code> = No.')])
        + G.callout('The artist never types an amount. The server knows what is due and records exactly that.')
        + G.h4('What each answer does')
        + '<div class="tw"><table class="flow-table"><tr><th>Answer</th><th>Result</th></tr>'
          '<tr><td>Yes</td><td>The rest is recorded as paid in cash. <code>paymentStatus</code> becomes <code>paid</code>, <code>balanceStatus</code> <code>received</code>, and the customer earns their cashback when the service completes. <b>A Yes is final.</b></td></tr>'
          '<tr><td>No</td><td><code>paymentStatus</code> stays <code>partially_paid</code> and <code>balanceStatus</code> is <code>not_received</code>. The rest stays owed and the service still completes, but no cashback is given.</td></tr>'
          '<tr><td>No, then Yes later</td><td>Allowed, even after the service is completed (the artist was paid afterwards). The cashback is given then, once.</td></tr>'
          '<tr><td>Yes, then No</td><td>400 <em>The remaining payment was already confirmed as received and cannot be changed</em></td></tr>'
          '<tr><td>Same answer twice</td><td>200, nothing changes and nothing is written again</td></tr></table></div>'
        + G.req_sample(no, title='Request · No') + G.resp_sample(no, title='Response · 200, No', open_=True)
        + G.req_sample(yes, title='Request · Yes') + G.resp_sample(yes, title='Response · 200, Yes')
        + G.resp_sample(final, title='Response · 400, a Yes cannot be changed back')
        + G.req_sample(not_applicable, title='Request · on a booking that is not an advance booking') + G.resp_sample(not_applicable, title='Response · 400 refused')
        + G.callout('Other refusals, all 400: the booking is not the artist\'s own; it is not <code>in_progress</code> (a first answer is only taken during the service); nothing is due. Only the booking\'s own artist can answer; the customer app cannot.'))


def completion_card():
    refused = [c for c in G.calls('PUT', '/artists/bookings/completion_pin/request/', 400) if 'remaining payment' in c['body']['message']][0]
    return G.card(
        'PUT', '/artists/bookings/completion_pin/request/ · /verify/',
        'For an advance booking, asking for the Completion PIN and verifying it are refused until the artist has answered the Yes / No question. A full booking is not affected.',
        'Artist', 'changed',
        G.before_now([
            ('Advance booking, not answered yet', '—', '400 <em>Confirm whether the remaining payment was received before completing the service</em> on both calls'),
            ('Advance booking, answered Yes or No', '—', 'The same steps as always: photo, Completion PIN, verify. Either answer is enough'),
            ('Full booking', 'Photo, PIN, verify', 'The same'),
            ('Cashback at completion', 'Always given', 'Given on a full booking, and on an advance booking only when the rest was received (Yes) or nothing was due')])
        + G.req_sample(refused) + G.resp_sample(refused, title='Response · 400 refused', open_=True,
                                                note='The completion photo check runs first, so the artist sees this message after the photo is uploaded.')
        + G.callout('Show the question when the service is in progress and the booking is an advance one with <code>balanceDue</code> above 0 and <code>balanceStatus</code> <code>null</code>: <em>Did you receive ₹1200 from the customer?</em> Yes / No. Then continue with the photo and the PIN as today.'))


def accept_card():
    return G.card(
        'PUT', '/artists/bookings/update_status/', 'The same request. Only the rule for <code>confirmed</code> changes for advance bookings.',
        'Artist', 'changed',
        G.before_now([('Accept (<code>confirmed</code>) a booking', 'Only after the whole total is settled', 'Full booking: the same. Advance booking: as soon as the <b>advance</b> is settled'),
                      ('Accept before the advance is paid', '400 <em>This booking cannot be confirmed until payment has been completed</em>', 'The same refusal')])
        + G.callout('So the service can start on the advance alone. The artist sees the rest only at the end, in the Yes / No question.'))


def build():
    create = create_card()
    initiate = initiate_card()
    group = group_card()
    cust_get = booking_reads_card('GET', '/customers/bookings/get/ · /get_all/', 'Customer',
                                  nth('GET', '/customers/bookings/get/', 200, 1), 2)
    art_get = booking_reads_card('GET', '/artists/bookings/get/ · /get_all/', 'Artist',
                                 nth('GET', '/artists/bookings/get_all/', 200, 0), 3, sample_title='Response · an advance booking after the artist ticked No',
                                 extra=G.callout('For the artist, <code>balanceStatus</code> <code>not_received</code> means they ticked No. It is shown to the customer too.'))
    accept = accept_card()
    confirm = confirm_card()
    completion = completion_card()
    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span class="mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M4 12h10M4 17h16"/></svg></span><span>SUNNDARI API</span></div>
    <nav><a href="#overview">What changed</a><a href="#flow">The flow</a><a href="#app">What the apps do</a><a href="#api">The API</a><a href="#values">Values and messages</a></nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">Frontend integration guide · partial payment only</span>
      <h1>20% advance payment</h1>
      <p class="sub">A customer can pay 20% online to book, and the rest goes to the artist at the end of the service. This guide lists only the endpoints this feature changes, with the old behaviour next to the new one. Everything else in the app is as it was.</p>
      <div class="meta-row">
        <div class="meta-chip"><span class="k">Base URL</span><span class="v">&#123;BASE_URL&#125;</span></div>
        <div class="meta-chip"><span class="k">Auth</span><span class="v">Bearer JWT</span></div>
        <div class="meta-chip"><span class="k">This change</span><span class="v">1 new · 7 changed</span></div>
        <div class="meta-chip"><span class="k">Breaking</span><span class="v">No, apps that ignore it keep working</span></div>
      </div>
    </div>
    <section id="overview">
      <h2>What changed</h2>
      <p class="section-dek">Before, every booking was paid in full online before the artist could accept it. Now the customer can choose, when creating the booking, to pay only the advance. The service can then start, and at the end the artist says whether the rest arrived.</p>
      <div class="tw"><table class="flow-table"><tr><th></th><th>Before</th><th>Now</th></tr>
        <tr><td>Customer pays online</td><td>The whole total</td><td>Full: the whole total (as before). Advance: 20%, e.g. ₹300 of ₹1500</td></tr>
        <tr><td>Artist can accept</td><td>After the full payment</td><td>Full: the same. Advance: after the advance</td></tr>
        <tr><td>The rest</td><td>—</td><td>₹1200 is handed to the artist after the service</td></tr>
        <tr><td>End of the service</td><td>Photo, Completion PIN</td><td>Advance: the artist answers Yes / No on the rest first, then photo and PIN</td></tr>
        <tr><td>Cashback</td><td>At completion</td><td>Full: the same. Advance: only when the rest was received</td></tr>
        <tr><td>Cancelled after the advance</td><td>—</td><td>The advance is refunded in full, like any paid booking</td></tr>
        <tr><td><code>paymentStatus</code></td><td>paid · unpaid · refunded</td><td>also <span class="badge badge-new">new</span> <code>partially_paid</code></td></tr></table></div>
      <div class="callout new"><b class="h">Old apps keep working</b><p>An app that never sends <code>payment_option</code> creates full bookings and pays them exactly as before. Two things to know: an older <b>artist</b> app will receive advance bookings made from newer customer apps, so it must add the Yes / No step or it cannot complete them; and any app that shows <code>paymentStatus</code> must handle the new value <code>partially_paid</code>.</p></div>
    </section>
    <section id="flow">
      <h2>The flow, step by step</h2>
      <div class="tw"><table class="flow-table"><tr><th>#</th><th>Who</th><th>What</th><th>Call</th></tr>
        <tr><td>1</td><td>Customer</td><td>Picks <em>Pay 20% now</em> and sees ₹300 now, ₹1200 later</td><td><code>POST /customers/bookings/create/</code> with <code>payment_option: "advance"</code></td></tr>
        <tr><td>2</td><td>Customer</td><td>Pays ₹300 and the app verifies it</td><td><code>POST /customers/payments/initiate/</code> (no amount), then <code>/verify/</code></td></tr>
        <tr><td>3</td><td>Artist</td><td>Accepts and starts the service as usual (start PIN)</td><td><code>PUT /artists/bookings/update_status/</code> and the start PIN calls</td></tr>
        <tr><td>4</td><td>Artist</td><td>At the end, before completing, sees <em>Did you receive ₹1200?</em> and ticks Yes or No</td><td><code>PUT /artists/bookings/balance/confirm/</code></td></tr>
        <tr><td>5</td><td>Artist</td><td>Uploads the photo and asks for the Completion PIN; the customer reads it out; the artist enters it</td><td>the completion calls, unchanged</td></tr>
        <tr><td>6</td><td>Customer</td><td>Sees <em>Completed</em>, and cashback if the answer was Yes</td><td><code>GET /customers/bookings/get/</code></td></tr></table></div>
    </section>
    <section id="app">
      <h2>What the apps do</h2>
      <ol class="check">
        <li><b>Customer app, booking screen.</b> Add a choice <em>Pay in full</em> / <em>Pay 20% now</em>. Send <code>payment_option</code> and show <code>advanceAmount</code> and <code>balanceAmount</code> from the create response. Hide the choice if the create call answers 400 for the advance.</li>
        <li><b>Customer app, payment screen.</b> For an advance booking call initiate with only <code>booking_id</code>. Open Razorpay with the returned <code>amount</code>. Never send <code>amount</code> for these bookings.</li>
        <li><b>Customer app, booking details.</b> Read <code>paymentSummary</code>: show <em>Paid ₹300 · ₹1200 to pay the artist</em> from <code>paidAmount</code> and <code>balanceDue</code>. Handle <code>partially_paid</code> in your payment-status badge.</li>
        <li><b>Customer app, cart.</b> Do not put an advance booking in the group checkout.</li>
        <li><b>Artist app, booking details.</b> Show the same <code>paymentSummary</code> so the artist knows how much to collect.</li>
        <li><b>Artist app, end of the service.</b> When <code>paymentOption</code> is <code>advance</code>, <code>balanceDue</code> is above 0 and <code>balanceStatus</code> is <code>null</code>, ask <em>Did you receive ₹{{balanceDue}}?</em> before the photo and PIN steps. Call <code>balance/confirm</code> with Yes or No, then continue.</li>
        <li><b>Artist app, a No.</b> Keep showing <code>balanceDue</code> after completion. If the artist is paid later they can answer Yes from the booking.</li>
        <li><b>Both apps, error messages.</b> Show the <code>message</code> from a 400, as for every other call.</li>
      </ol>
    </section>
    <section id="api" class="apisec"><h2>The API <span class="count">8</span></h2>{create}{initiate}{group}{cust_get}{art_get}{accept}{confirm}{completion}</section>
    <section id="values">
      <h2>Values and messages</h2>
      <div class="tw"><table class="kv">
        <tr><td><code>paymentOption</code></td><td><code>full</code> · <code>advance</code></td></tr>
        <tr><td><code>paymentStatus</code></td><td><code>unpaid</code> · <code>paid</code> · <code>partially_paid</code> (new) · <code>refunded</code></td></tr>
        <tr><td><code>balanceStatus</code></td><td><code>null</code> (not answered, or a full booking) · <code>received</code> · <code>not_received</code></td></tr>
        <tr><td>Money</td><td>Strings with two decimals (<code>"300.00"</code>) in the booking; <code>amount</code> in the payment order is in paise</td></tr>
        <tr><td>Advance share</td><td>20% by default, rounded to the paisa; a server setting, so read the amounts instead of calculating them</td></tr>
        <tr><td>Refused (400)</td><td>
          <em>The advance payment option is not available for this booking amount; pay in full instead</em><br>
          <em>This is an advance-payment booking: the amount to pay now is set by the server</em><br>
          <em>The advance for this booking is already paid; the rest is handed to the artist after the service (to pay it online, ask for a balance payment)</em><br>
          <em>An advance-payment booking has to be paid on its own, not in a multi-booking checkout</em><br>
          <em>Confirm whether the remaining payment was received before completing the service</em><br>
          <em>This booking has no remaining payment to confirm</em><br>
          <em>The remaining payment can only be confirmed while the service is in progress</em><br>
          <em>The remaining payment was already confirmed as received and cannot be changed</em><br>
          <em>Nothing is left to pay on this booking</em></td></tr>
      </table></div>
    </section>
    <footer>Generated {date.today().isoformat()} · partial (advance) payment only · samples recorded from the real server by <code>tests/collect_advance_examples.py</code></footer>
  </main>
</div>
"""
    head = ('<title>Advance Payment Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{G.CSS}\n</style>\n')
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n'
            + head + '</head><body>\n' + body + '\n</body></html>\n')
    full = re.sub(r'rzp_(?:test|live)_\w+', 'rzp_test_&lt;key_id&gt;', full)
    out = os.path.join(G.ROOT, 'docs', 'sundari-advance-payment-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB)')


if __name__ == '__main__':
    build()
