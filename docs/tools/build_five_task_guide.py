#!/usr/bin/env python3
"""Guide for the five-task round: package price floor, one travel fee per visit, promo codes on a group payment, accept push,
onboarding alert and approval push. Same look as the other guides. Hand-written (no recorded calls).

    venv/bin/python docs/tools/build_five_task_guide.py

Outputs docs/sundari-five-task-guide.html (a plain file; nothing is published).
"""
import os
import re
from datetime import date

import build_round_guide as G


def table(head, rows):
    th = ''.join(f'<th>{h}</th>' for h in head)
    tr = ''.join('<tr>' + ''.join(f'<td>{c}</td>' for c in r) + '</tr>' for r in rows)
    return f'<div class="tw"><table class="flow-table"><tr>{th}</tr>{tr}</table></div>'


def kv(rows):
    return '<div class="tw"><table class="kv">' + ''.join(f'<tr><td>{a}</td><td>{b}</td></tr>' for a, b in rows) + '</table></div>'


def pre(title, text):
    return G.sample(title, text)


def section(sid, title, dek, body):
    return f'<section id="{sid}"><h2>{title}</h2><p class="section-dek">{dek}</p>{body}</section>'


def build():
    s1 = section('t1', '1 · Package price floor', 'An artist can now price a package from ₹1 (it was ₹500).', kv([
        ('Calls', '<code>POST /artists/packages/create/</code> and <code>PUT /artists/packages/update/</code>, field <code>price</code>'),
        ('New rule', 'Price must be <b>at least ₹1</b>, the payment gateway minimum. Anything lower is a <b>400</b>.'),
        ('Flutter', 'Remove the ₹500 minimum from the package form and show "at least ₹1". The server is the source of truth.')]))

    s2 = section('t2', '2 · One travel fee per visit', 'Booking several services for the same visit charges the artist\'s travel fee once, not once per booking.',
        kv([
            ('What is a visit', 'Same customer, artist, day, address and booking type.'),
            ('New field', '<code>visit_group</code> (string, max 40). Returned by <code>POST /customers/bookings/create/</code>, by the idempotent repeat of it, and as <code>visitGroup</code> on booking details and lists.'),
            ('How the app uses it', 'Create the first booking without it and keep the returned <code>visit_group</code>. Send that value when creating the other services of the <b>same visit</b>. Leave it out for a new visit.'),
            ('Who carries the fee', 'The first booking carries it. If that booking is cancelled (by the customer, the artist, or the stale-pending sweep) the fee moves to the next unpaid booking of the visit. If every other booking is already paid, it stays with the cancelled one and is refunded with it.'),
            ('Per-km travel', 'Not charged today and unchanged.')])
        + pre('Request · second service of the same visit', '{\n  "artist_id": 12, "package_id": 40, "location_type_id": 1,\n  "booking_date": "20-12-26", "start_time": "12:00:00",\n  "address_id": 7,\n  "visit_group": "<value returned by the first booking>"\n}')
        + table(['Refused with 400', 'When'], [
            ('This visit reference is not valid for you and this artist', 'Unknown, someone else\'s or another artist\'s <code>visit_group</code>'),
            ('Services in one visit must be on the same day, at the same address and booking type', 'The new booking does not match the visit')]))

    s3 = section('t3', '3 · Promo codes on a group payment', '<code>POST /customers/payments/initiate_group/</code> now accepts an optional <code>promo_code</code> (percent codes).',
        kv([
            ('Discount', 'The code\'s percent comes off each booking\'s own amount, so the group pays services + one travel fee − the percent of that total. Example: ₹4,700 at 10% → ₹4,230.'),
            ('Uses', 'All bookings of the checkout count as <b>one use</b> of the code. It becomes final when the order is paid.'),
            ('Cancelling', 'Cancelling one booking gives back only its share; the code stays in use for the others. Cancelling all of them returns the code. A failed, abandoned or replaced checkout frees the code.'),
            ('Not allowed', 'A code covering <b>100%</b> (pay those bookings one at a time), a code together with coins (<code>redemption_tier_id</code>), advance-plan bookings, bookings that already have money paid.'),
            ('Server decides', 'The app sends only <code>booking_ids</code> and <code>promo_code</code>. Amounts in the body are ignored.')])
        + pre('Request', '{ "booking_ids": [3, 4], "promo_code": "SAVE10" }')
        + pre('Response · 201 (same promo fields as the single payment)', '{\n  "status": true,\n  "message": "Payment initiated. Complete payment using the returned order reference.",\n  "data": {\n    "order_id": 1, "payment_ids": [4, 5],\n    "gateway_order_id": "order_...", "amount": 360000, "currency": "INR",\n    "promo_code": "SAVE10", "discount_amount": "400.00",\n    "payable_amount": "3600.00", "fully_covered_by_promo": false\n  }\n}')
        + pre('Response · 400, a code covering everything', '{ "status": false, "message": "Value Error This code covers the whole amount, so it cannot be used when paying several bookings together. Pay the bookings one at a time" }')
        + G.callout('The full recorded samples for the promo calls are in <code>sundari-customer-promo-guide.html</code>.'))

    s4 = section('t4', '4 · Push to the customer when the artist accepts', 'The customer\'s device now gets a real push when a booking is confirmed.',
        kv([
            ('Type', '<code>booking_confirmed</code>, with <code>booking_id</code>'),
            ('Every push now also carries', '<code>type</code>, <code>role</code> (the receiver\'s role: customer or artist), and, where relevant, <code>booking_id</code> / <code>artist_id</code> as strings.'),
            ('Devices', 'One device token per user, as before: the last device that signed in receives the push.'),
            ('Flutter', 'Open the booking screen from <code>booking_id</code> when <code>role</code> matches the signed-in role. (unverified: the Flutter source is not in this repo, so confirm the navigation there.)')]))

    s5 = section('t5', '5 · Onboarding alert and approval push', 'Two notifications around artist approval.',
        kv([
            ('Admin SMS', 'When an artist finishes onboarding (<code>submit_extract</code>, once per submission), an SMS goes to the admin number: <em>Sunndari: Naye artist ne onboarding poori kar li hai. Artist: {name}, ID: {artist_id}. Kripya admin panel mein review karke approve karein. - Sunndari</em>. Sent in the background with retries and never blocks the artist\'s submit.'),
            ('Artist push on approval', '<code>artist_approved</code> with <code>artist_id</code>, sent when an admin approves through the admin panel API <b>or</b> the Django admin. The text depends on whether the registration fee is still due.'),
            ('Flutter', 'Handle <code>type = artist_approved</code>: refresh the profile and, if the fee is due, route to the registration payment.')])
        + G.callout('The SMS needs a DLT-registered template before real sends. Server settings: <code>ADMIN_ALERT_PHONE</code>, <code>SMS_ADMIN_ONBOARDING_TEMPLATE</code>.', 'warn' if False else ''))

    deploy = section('deploy', 'Deploy notes', 'For the server.', kv([
        ('Migrations', '<code>python manage.py migrate</code>: customers 0013 (visit_group) and artists 0029 (promo redemption order link).'),
        ('Settings', 'Set <code>ADMIN_ALERT_PHONE=+919838308712</code> and a DLT-registered <code>SMS_ADMIN_ONBOARDING_TEMPLATE</code>.'),
        ('Restart', 'The app and Celery (a new task sends the admin SMS).'),
        ('Breaking', 'None. Requests without <code>visit_group</code> or <code>promo_code</code> behave as before.')]))

    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span class="mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M4 12h10M4 17h16"/></svg></span><span>SUNNDARI API</span></div>
    <nav><a href="#t1">1 · Price floor</a><a href="#t2">2 · Visit travel fee</a><a href="#t3">3 · Group promo</a><a href="#t4">4 · Accept push</a><a href="#t5">5 · Onboarding / approval</a><a href="#deploy">Deploy</a></nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">Customer and Artist App integration guide · this round</span>
      <h1>Five changes: price floor, visit travel fee, group promo, pushes</h1>
      <p class="sub">What changed on the server and what each app has to do. Nothing here breaks an existing call.</p>
      <div class="meta-row">
        <div class="meta-chip"><span class="k">Base URL</span><span class="v">&#123;BASE_URL&#125;</span></div>
        <div class="meta-chip"><span class="k">Auth</span><span class="v">Bearer JWT</span></div>
        <div class="meta-chip"><span class="k">Breaking</span><span class="v">None</span></div>
      </div>
    </div>
    {s1}{s2}{s3}{s4}{s5}{deploy}
    <footer>Generated {date.today().isoformat()} · five-task round</footer>
  </main>
</div>
"""
    head = ('<title>Five Task Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{G.CSS}\n</style>\n')
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n'
            + head + '</head><body>\n' + body + '\n</body></html>\n')
    full = re.sub(r'rzp_(?:test|live)_\w+', 'rzp_test_&lt;key_id&gt;', full)
    out = os.path.join(G.ROOT, 'docs', 'sundari-five-task-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB)')


if __name__ == '__main__':
    build()
