#!/usr/bin/env python3
"""Guide for ONE feature: promo codes on a customer's booking payment. Same look as the other guides.

    venv/bin/python manage.py test tests.collect_promo_examples      # records the real calls (once)
    venv/bin/python docs/tools/build_customer_promo_guide.py

Outputs docs/sundari-customer-promo-guide.html (a plain file; nothing is published).
"""
import json
import os
import re
from datetime import date

import build_round_guide as G

HERE = G.HERE
G.CALLS = json.load(open(os.path.join(HERE, 'promo_examples.json'), encoding='utf-8'))   # this guide's own recorded calls


def find(method, path, status=None, **request):
    """The recorded call whose request (or query) contains every given key/value."""
    for c in G.calls(method, path, status):
        body = {**(c.get('request') or {}), **(c.get('params') or {})}
        if all(body.get(k) == v for k, v in request.items()):
            return c
    raise SystemExit(f'no recorded call: {method} {path} {status} {request}')


def initiate(status, **request):
    return find('POST', '/customers/payments/initiate/', status, **request)


def only_keys(call, *keys):
    """A booking response cut down to the fields this guide is about."""
    data = call['body']['data']
    return {**call, 'body': {**call['body'], 'data': {k: v for k, v in data.items() if k in keys}}}


def list_card():
    plain = G.calls('GET', '/customers/promo/get_all/', 200, lambda c: not c.get('params'))[0]
    priced = find('GET', '/customers/promo/get_all/', 200, booking_id=1)
    used = G.calls('GET', '/customers/promo/get_all/', 200, lambda c: (c.get('params') or {}).get('booking_id') == 2)[0]
    return G.card(
        'GET', '/customers/promo/get_all/',
        'The promo codes to show the customer: the ones an admin has marked <em>show in app</em> that this customer can use now. Pass <code>booking_id</code> to price each code for the booking being paid. Read-only: nothing is recorded.',
        'Customer', 'new',
        G.h4('Query')
        + G.fields([
            ('booking_id', 'integer', 'optional', 'One of this customer&#39;s bookings. Adds <code>totalAmount</code>, <code>discountAmount</code> and <code>payableAmount</code> to every code, and leaves out a code that does not apply to that booking. A booking that cannot take a promo at all (advance plan, part paid, closed) returns an empty list. Another customer&#39;s booking: 400 <em>Booking not found</em>.'),
            ('page_num', 'integer', 'optional', 'Page number, from 1.'),
            ('limit', 'integer', 'optional', 'Records per page, as in every list.')])
        + G.h4('Response fields <small>inside <code>data.data[]</code></small>')
        + G.fields([
            ('promoCode', 'string', 'always', 'The code, upper case. Send it back as typed or as shown.'),
            ('discountPercent', 'string', 'always', 'Percent off the booking total, e.g. <code>"10.00"</code>.'),
            ('validFrom / validUntil', 'string | null', 'always', 'When the code works. <code>null</code> means no limit on that side.'),
            ('totalAmount / discountAmount / payableAmount', 'string', 'only with <code>booking_id</code>', 'What the booking costs, what the code takes off, and what the customer would pay.')], first='Field')
        + G.req_sample(plain, title='Request · the codes in the app') + G.resp_sample(plain, title='Response · 200', open_=True)
        + G.req_sample(priced, title='Request · priced for the booking being paid') + G.resp_sample(priced, title='Response · 200, with the amounts')
        + G.resp_sample(used, title='Response · 200, a code the customer has already used is no longer listed')
        + G.callout('A code that is <b>not</b> listed here (the admin did not mark it <em>show in app</em>) still works when the customer types it. Do not treat this list as the only valid codes.'))


def validate_card():
    ok = find('POST', '/customers/promo/validate/', 200, promo_code='save10')
    free = find('POST', '/customers/promo/validate/', 200, promo_code='FREE')
    bad = find('POST', '/customers/promo/validate/', 400, promo_code='NOSUCH')
    expired = find('POST', '/customers/promo/validate/', 400, promo_code='OLD5')
    used = find('POST', '/customers/promo/validate/', 400, promo_code='SAVE10')
    return G.card(
        'POST', '/customers/promo/validate/',
        'What would this code do for this booking? Call it when the customer types a code or taps one from the list, and show the amounts it returns. It records nothing: the code is only taken when the payment is started.',
        'Customer', 'new',
        G.h4('Request body')
        + G.fields([('booking_id', 'integer', 'required', 'The booking being paid. It must be this customer&#39;s own and still open.'),
                    ('promo_code', 'string', 'required', 'The code. Capital letters and spaces around it do not matter.')])
        + G.h4('Response fields <small>inside <code>data</code></small>')
        + G.fields([
            ('promoCode', 'string', 'always', 'The code, upper case.'),
            ('bookingId', 'integer', 'always', 'The booking.'),
            ('totalAmount', 'string', 'always', 'The whole booking: service + add-ons + travel fee.'),
            ('discountPercent / discountAmount', 'string', 'always', 'The percent and what it takes off the total (rounded to the paisa).'),
            ('payableAmount', 'string', 'always', '<code>totalAmount − discountAmount</code>: what the customer pays.'),
            ('currency', 'string', 'always', '<code>INR</code>.'),
            ('requiresPayment', 'boolean', 'always', '<code>false</code> when the code covers the whole booking: there will be no gateway step.')])
        + G.req_sample(ok, title='Request') + G.resp_sample(ok, title='Response · 200', open_=True)
        + G.resp_sample(free, title='Response · 200, a 100% code (<code>requiresPayment: false</code>)')
        + G.resp_sample(bad, title='Response · 400, no such code') + G.resp_sample(expired, title='Response · 400, outside its dates')
        + G.resp_sample(used, title='Response · 400, this customer has already used it')
        + G.callout('The amounts are shown to the customer, <b>not</b> sent back. The server works them out again when the payment starts: nothing the app sends can change what is charged.'))


def initiate_card():
    plain = initiate(201, booking_id=1)
    paid = initiate(201, booking_id=1, promo_code='SAVE10')
    again = initiate(200, promo_code='save10')
    coins = initiate(400, redemption_tier_id=1)
    part = initiate(400, amount=500)
    free = initiate(201, promo_code='FREE')
    return G.card(
        'POST', '/customers/payments/initiate/',
        'One new optional field, <code>promo_code</code>, and four new fields in the response when it is used. Leave the field out and the call behaves exactly as before.',
        'Customer', 'changed',
        G.before_now([
            ('Paying with a promo code', 'Not possible', 'Send <code>promo_code</code>. The gateway order is for the <b>discounted</b> amount only'),
            ('The response without a code', 'The same fields', '<b>Unchanged</b>: no promo fields are added'),
            ('The same code sent again (a double tap, a retry)', '—', '<b>200</b> with the same open order. No second payment is created'),
            ('A different code, or no code, after a code was used here', '—', 'The earlier attempt is replaced and its code is freed'),
            ('A code that covers the whole booking', '—', '<b>201</b> with <code>fully_covered_by_promo: true</code>, no <code>gateway_order_id</code>. The booking is paid on the spot: do <b>not</b> open the gateway or call verify')])
        + G.h4('Request body <small>unchanged except the last field</small>')
        + G.fields([('booking_id', 'integer', 'required', 'The booking.'),
                    ('promo_code', 'string', 'optional', 'The code. With it, the <b>whole</b> booking is paid: do not send <code>amount</code>, <code>payment_type</code> or <code>redemption_tier_id</code>.')])
        + G.h4('New response fields <small>only when <code>promo_code</code> was sent</small>')
        + G.fields([
            ('promo_code', 'string', 'with a code', 'The code applied.'),
            ('discount_amount', 'string', 'with a code', 'What it took off, e.g. <code>"200.00"</code>.'),
            ('payable_amount', 'string', 'with a code', 'What is charged, e.g. <code>"1800.00"</code>. The gateway <code>amount</code> is the same figure in paise.'),
            ('fully_covered_by_promo', 'boolean', 'with a code', '<code>true</code> when nothing is left to charge.')])
        + G.req_sample(plain, title='Request · without a code (unchanged)') + G.resp_sample(plain, title='Response · 201, no promo fields')
        + G.req_sample(paid, title='Request · with a code') + G.resp_sample(paid, title='Response · 201', open_=True,
                       note='Open the gateway with <code>gateway_order_id</code> and <code>amount</code> exactly as before. Show <code>payable_amount</code> and <code>discount_amount</code> to the customer.')
        + G.resp_sample(again, title='Response · 200, the same code again returns the open order')
        + G.resp_sample(free, title='Response · 201, a 100% code: nothing to pay')
        + G.resp_sample(coins, title='Response · 400, a code together with coins') + G.resp_sample(part, title='Response · 400, a code with a part amount')
        + G.callout('The customer pays through the gateway and your existing <code>verify</code> call settles it. <b>Nothing else changes</b> in verify: the booking counts as fully paid because the discount counts as paid value.'))


def group_card():
    ok = find('POST', '/customers/payments/initiate_group/', 201, promo_code='SAVE10')
    full = find('POST', '/customers/payments/initiate_group/', 400, promo_code='FULL')
    return G.card(
        'POST', '/customers/payments/initiate_group/',
        'Accepts an optional <code>promo_code</code> (a percent code). The percent comes off each booking, so the group pays the services plus one travel fee minus the code\'s percent of that total. All the bookings together count as <b>one use</b> of the code. A code that covers the whole amount (100%) is refused for a group; the customer pays those bookings one at a time. A code cannot be combined with coins.',
        'Customer', 'changed',
        G.before_now([('<code>promo_code</code> in the body', 'Refused', 'Works. The response carries <code>promo_code</code>, <code>discount_amount</code>, <code>payable_amount</code> and <code>fully_covered_by_promo</code>, like the single payment'),
                      ('A code covering 100%', 'Refused', '<b>400</b> <em>This code covers the whole amount, so it cannot be used when paying several bookings together. Pay the bookings one at a time</em>. Nothing is created'),
                      ('Cancelling one booking of a paid group', 'n/a', 'Gives back only that booking\'s share; the code stays in use for the others. Cancelling all of them returns the code')])
        + G.req_sample(ok, title='Request') + G.resp_sample(ok, title='Response · 201', open_=True)
        + G.req_sample(full, title='Request · a code covering everything') + G.resp_sample(full, title='Response · 400'))


def cancel_card():
    cancel = G.calls('PUT', '/customers/bookings/cancel/', 200)[0]
    return G.card(
        'PUT', '/customers/bookings/cancel/',
        'Same request and response. Cancelling a booking now also gives the promo code back: after the refund, the customer can use the code again on another booking.',
        'Customer', 'changed',
        G.before_now([('A paid booking cancelled, the refund goes through', '—', 'The code use is given back with the refund')
                      , ('A booking cancelled while a promo payment was still open (unpaid)', '—', 'The code is freed at once'),
                      ('The refund fails and is retried', '—', 'The code stays used until the refund goes through')])
        + G.req_sample(cancel, title='Request') + G.resp_sample(cancel, title='Response · 200', open_=True)
        + G.callout('The refund returns what the customer <b>paid</b> (the discounted amount). The discount itself is never refunded as money: it was never charged.'))


def booking_card():
    started, paid, refunded = G.calls('GET', '/customers/bookings/get/', 200)[:3]
    keys = ('bookingId', 'totalAmount', 'originalAmount', 'discountAmount', 'promoCode', 'paymentStatus', 'paymentSummary')
    samples = ''.join(
        G.resp_sample(only_keys(call, *keys), title=f'Response · 200 · {label} (only the amount fields)', open_=opened)
        for call, label, opened in ((started, 'payment started', True), (paid, 'paid', False), (refunded, 'cancelled and refunded', False)))
    return G.card(
        'GET', '/customers/bookings/get/',
        '<code>totalAmount</code> is now <b>what the customer pays</b>: a promo code that is being paid with, or was paid with, is already taken off. The same applies to every booking in <code>GET /customers/bookings/get_all/</code>. The artist&#39;s booking calls are unchanged.',
        'Customer', 'changed',
        G.before_now([('totalAmount and paymentSummary.totalAmount', 'The price before the code', '<b>The price after the code</b>'),
                      ('paymentSummary.paidAmount', 'Included the discount', 'Only money (and coins) paid'),
                      ('originalAmount, discountAmount, promoCode', 'Not sent', 'Always sent: <code>"0.00"</code> and <code>null</code> without a code')])
        + G.fields([('totalAmount', 'string', 'always', 'What the customer pays. <b>Do not subtract the discount from it again.</b>'),
                    ('originalAmount', 'string', 'always', 'The price before any code.'),
                    ('discountAmount', 'string', 'always', 'What the code takes off; <code>"0.00"</code> without one.'),
                    ('promoCode', 'string | null', 'always', 'The code behind the discount.')], first='Field')
        + G.req_sample(started, title='Request') + samples
        + G.callout('The discount shows from the moment the payment is started. It goes away if the payment fails, if the customer starts again without the code (also through a group checkout), or about 30 minutes after an unpaid start. A refunded booking keeps showing what had been charged. Sorting and filtering the list by <code>totalAmount</code> still use the price before the code, and so does the live booking document in Firestore: read prices from these calls.'))


def build():
    cards = [list_card(), validate_card(), initiate_card(), group_card(), cancel_card(), booking_card()]
    api = ''.join(cards)
    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span class="mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M4 12h10M4 17h16"/></svg></span><span>SUNNDARI API</span></div>
    <nav><a href="#overview">What is new</a><a href="#rules">The rules</a><a href="#flow">The flow</a><a href="#app">What the app does</a><a href="#api">The API</a><a href="#values">Values and messages</a></nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">Customer App integration guide · promo codes</span>
      <h1>Promo codes on a booking payment</h1>
      <p class="sub">A customer can now take a percentage off a booking by entering a promo code at payment. The server works out the discount, charges the rest through the gateway, and the artist is paid as if the customer paid in full: the platform bears the discount. This guide covers only the calls this feature adds or changes.</p>
      <div class="meta-row">
        <div class="meta-chip"><span class="k">Base URL</span><span class="v">&#123;BASE_URL&#125;</span></div>
        <div class="meta-chip"><span class="k">Auth</span><span class="v">Bearer JWT (Customer)</span></div>
        <div class="meta-chip"><span class="k">This round</span><span class="v">2 new · 4 changed</span></div>
        <div class="meta-chip"><span class="k">Breaking</span><span class="v">None. A payment without <code>promo_code</code> behaves exactly as before</span></div>
      </div>
    </div>
    <section id="overview">
      <h2>What is new</h2>
      <p class="section-dek">Two new calls and one new field. The codes are made by an admin; the app lists some of them and lets the customer type any.</p>
      <div class="tw"><table class="flow-table"><tr><th>Need</th><th>Call</th></tr>
        <tr><td>Show the codes available</td><td><code>GET /customers/promo/get_all/</code> <small>(new)</small></td></tr>
        <tr><td>Check a code the customer typed or tapped, and show the amounts</td><td><code>POST /customers/promo/validate/</code> <small>(new)</small></td></tr>
        <tr><td>Pay with the code</td><td><code>POST /customers/payments/initiate/</code> with <code>promo_code</code> <small>(changed)</small></td></tr>
        <tr><td>Confirm the payment</td><td><code>POST /customers/payments/verify/</code> <small>(unchanged)</small></td></tr></table></div>
    </section>
    <section id="rules">
      <h2>The rules</h2>
      <div class="tw"><table class="kv">
        <tr><td>What is discounted</td><td>A <b>percent</b> of the booking&#39;s whole total: service + add-ons + travel fee. There is no fixed-amount code, minimum order or maximum discount.</td></tr>
        <tr><td>Who pays for it</td><td>The platform. The artist&#39;s commission and payout are worked out on the full price, so a promo never lowers what an artist earns.</td></tr>
        <tr><td>How often</td><td><b>Once per customer per code.</b> A code can also have a total limit and a start and end date. The use is given back if the booking is cancelled and refunded, or if the payment fails or is abandoned.</td></tr>
        <tr><td>Which codes are listed</td><td>An admin marks a code <em>show in app</em>. Other codes are not listed but work when typed.</td></tr>
        <tr><td>Not allowed (this version)</td><td>A booking on the <b>20% advance</b> plan, a code covering <b>100%</b> on a <b>group</b> checkout, a payment that also <b>redeems coins</b>, and a <b>part amount</b>. A booking that already has money paid on it cannot take a code either.</td></tr>
        <tr><td>A 100% code</td><td>Nothing is charged and no gateway order is made. The booking is paid immediately.</td></tr>
        <tr><td>Never below ₹1</td><td>A code that would leave less than ₹1 (but not nothing) to pay is refused for that booking: the gateway cannot charge it.</td></tr>
      </table></div>
    </section>
    <section id="flow">
      <h2>The flow, step by step</h2>
      <div class="tw"><table class="flow-table"><tr><th>#</th><th>What the app does</th><th>Call</th></tr>
        <tr><td>1</td><td>On the payment screen, offer a promo field and, optionally, the listed codes with their prices</td><td><code>GET /customers/promo/get_all/?booking_id=…</code></td></tr>
        <tr><td>2</td><td>The customer taps or types a code: show the discount and the new total. An error is shown as the message</td><td><code>POST /customers/promo/validate/</code></td></tr>
        <tr><td>3</td><td>Pay: send the same code. <b>Use the amount from this response</b>, not the one from step 2</td><td><code>POST /customers/payments/initiate/</code> with <code>promo_code</code></td></tr>
        <tr><td>4a</td><td>If <code>fully_covered_by_promo</code> is <code>false</code>: open the gateway with <code>gateway_order_id</code>, then verify as always</td><td>gateway, then <code>POST /customers/payments/verify/</code></td></tr>
        <tr><td>4b</td><td>If it is <code>true</code>: the booking is already paid. Show success. No gateway, no verify</td><td>—</td></tr></table></div>
    </section>
    <section id="app">
      <h2>What the app does</h2>
      <ol class="check">
        <li><b>Send the whole booking.</b> With a code, send only <code>booking_id</code> and <code>promo_code</code>. Do not send <code>amount</code>, <code>payment_type</code> or <code>redemption_tier_id</code>: they are refused. If the customer has coins selected, ask them to choose coins or a code.</li>
        <li><b>Hide the code field</b> on a booking on the advance plan. On the group checkout, show it and send <code>promo_code</code> along with <code>booking_ids</code>.</li>
        <li><b>Trust the initiate response.</b> The validate call is a preview. The discount can differ if the code ended, was used up or was used on another device between the two calls. Show the amounts from the response that creates the payment.</li>
        <li><b>Handle the 200.</b> The same code sent twice returns the open order with status 200. Treat it as the same payment, not an error.</li>
        <li><b>Changing the code.</b> If the customer changes or removes the code and pays again, just call initiate again: the earlier attempt is replaced and its code freed. Do not wait for the first order to expire.</li>
        <li><b>A code that is refused</b> comes back as a 400 whose <code>message</code> says why. Show it as it is.</li>
        <li><b>An abandoned payment frees the code</b> after about 30 minutes, so a customer who closes the app can use it again. They can also start a new payment on the same booking straight away.</li>
        <li><b>The booking shows the discount.</b> <code>totalAmount</code> is already the amount to pay; show <code>originalAmount</code> struck through and <code>discountAmount</code> as the saving. Never subtract the discount yourself.</li>
        <li><b>Retrying a payment:</b> send the booking&#39;s <code>promoCode</code> as <code>promo_code</code> again. A payment started without it charges the full price.</li>
        <li><b>Do not store codes.</b> The list changes: ask the server each time the payment screen opens.</li>
      </ol>
    </section>
    <section id="api" class="apisec"><h2>The API <span class="count">6</span></h2>{api}</section>
    <section id="values">
      <h2>Values and messages</h2>
      <div class="tw"><table class="kv">
        <tr><td>Refused (400), the code</td><td>
          <em>Invalid promo code</em> (no such code, or not for customers)<br>
          <em>This promo code is not valid at this time</em> (before its start or after its end)<br>
          <em>You have already used this promo code</em><br>
          <em>This promo code has been fully redeemed</em> (its total limit is reached)<br>
          <em>This promo code cannot be applied to this booking</em> (the booking is closed, part paid, or the discount would leave less than ₹1)</td></tr>
        <tr><td>Refused (400), the payment</td><td>
          <em>A promo code cannot be used together with coin redemption</em><br>
          <em>A promo code applies to the whole booking, so a part amount or another payment type cannot be chosen with it</em><br>
          <em>Promo codes cannot be used on a booking with the advance payment option yet</em><br>
          <em>This code covers the whole amount, so it cannot be used when paying several bookings together. Pay the bookings one at a time</em><br>
          <em>Booking not found</em> (not this customer&#39;s booking)<br>
          <em>A payment for this booking is already in progress; complete or wait for it before starting another</em> (a second request arrived while the first was still creating its order: wait a moment and retry)</td></tr>
        <tr><td>A late payment</td><td>If the customer pays an order that was already replaced, and the booking is still open, the payment is accepted and the code counts as used. If the booking is closed, or the code was used elsewhere in the meantime, the payment is refunded to the customer automatically.</td></tr>
        <tr><td>Amounts</td><td>Strings with two decimals (<code>"1800.00"</code>) in the promo calls and the new initiate fields. The gateway <code>amount</code> is in paise (an integer), as before.</td></tr>
        <tr><td>Field names</td><td>The two new promo calls answer in <code>camelCase</code> (<code>promoCode</code>); the payment call keeps its existing <code>snake_case</code> (<code>promo_code</code>).</td></tr>
      </table></div>
    </section>
    <footer>Generated {date.today().isoformat()} · customer promo codes · samples recorded from the real server by <code>tests/collect_promo_examples.py</code></footer>
  </main>
</div>
"""
    head = ('<title>Customer Promo Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{G.CSS}\n</style>\n')
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n'
            + head + '</head><body>\n' + body + '\n</body></html>\n')
    full = re.sub(r'rzp_(?:test|live)_\w+', 'rzp_test_&lt;key_id&gt;', full)
    out = os.path.join(G.ROOT, 'docs', 'sundari-customer-promo-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB)')


if __name__ == '__main__':
    build()
