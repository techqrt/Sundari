#!/usr/bin/env python3
"""Guide for ONE round of changes: an artist deleting their own account and coming back, one phone number for one role, and
no money kept for an artist who has left. Same look as the other guides, old behaviour next to new.

    venv/bin/python manage.py test tests.collect_account_examples      # records the real calls (once)
    venv/bin/python docs/tools/build_account_guide.py

Outputs docs/sundari-account-guide.html (a plain file; nothing is published).
"""
import json
import os
import re
from datetime import date

import build_round_guide as G

HERE = G.HERE
G.CALLS = json.load(open(os.path.join(HERE, 'account_examples.json'), encoding='utf-8'))   # this guide's own recorded calls


def nth(method, path, status, n=0, where=None):
    return G.calls(method, path, status, where)[n]


def body_has(**request):
    return lambda c: all((c.get('request') or {}).get(k) == v for k, v in request.items())


def delete_card():
    ok = nth('DELETE', '/artists/account/delete/', 200)
    not_own = nth('DELETE', '/artists/account/delete/', 400, 0)
    open_booking = nth('DELETE', '/artists/account/delete/', 400, 1)
    return G.card(
        'DELETE', '/artists/account/delete/',
        'The artist deletes their own account. Nothing is erased: the account is switched off, so bookings, reviews and payments keep their history, and the same artist can come back later with the same phone number.',
        'Artist', 'new',
        G.h4('Query parameters')
        + G.fields([('user_id', 'integer', 'required', 'The artist&#39;s own <code>user_id</code> (the one received at login). Another id is refused, so one account can never delete another.')], first='Parameter')
        + G.h4('What happens')
        + '<div class="tw"><table class="flow-table"><tr><th>When</th><th>Result</th></tr>'
          '<tr><td>Own <code>user_id</code>, no open booking</td><td>200. The account is switched off, the login stops working at once (every token), bookings are switched OFF, the device is cleared so no push reaches it</td></tr>'
          '<tr><td>A paid, confirmed or in-progress booking is still open</td><td>400. Nothing changes. Ask the artist to complete or cancel it first</td></tr>'
          '<tr><td>Someone else&#39;s <code>user_id</code></td><td>400. Nothing changes</td></tr>'
          '<tr><td>A customer calls it</td><td>400 <em>Artist not found</em>. Customers use <code>DELETE /customers/account/delete/</code></td></tr>'
          '<tr><td>No <code>user_id</code></td><td>400 (validation)</td></tr>'
          '<tr><td>The same call again with the old token</td><td>401, because the account is already off</td></tr></table></div>'
        + G.req_sample(ok, title='Request') + G.resp_sample(ok, title='Response · 200', open_=True)
        + G.resp_sample(open_booking, title='Response · 400, a paid booking is still open')
        + G.resp_sample(not_own, title='Response · 400, not the artist&#39;s own id')
        + G.sample('Response · 401, any later call with the old token', 'HTTP 401\n\n(an authentication error: the token is no longer accepted)', plain=True)
        + G.callout('After a 200 clear the saved tokens and send the artist to the first screen. Do not call any other artist API with the old token. Customers stop seeing this artist at once; a customer who had already started paying is refunded (see <code>POST /customers/payments/verify/</code>).'))


def customer_delete_card():
    ok = nth('DELETE', '/customers/account/delete/', 200)
    not_own = nth('DELETE', '/customers/account/delete/', 400, 0)
    open_booking = nth('DELETE', '/customers/account/delete/', 400, 1)
    return G.card(
        'DELETE', '/customers/account/delete/',
        'The customer deletes their own account. Nothing is erased: the account is switched off, so bookings, payments, reviews, addresses and coins keep their history, and the same customer can come back later with the same phone number.',
        'Customer', 'new',
        G.h4('Query parameters')
        + G.fields([('user_id', 'integer', 'required', 'The customer&#39;s own <code>user_id</code> (the one received at login). Another id is refused, so one account can never delete another.')], first='Parameter')
        + G.h4('What happens')
        + '<div class="tw"><table class="flow-table"><tr><th>When</th><th>Result</th></tr>'
          '<tr><td>Own <code>user_id</code>, no open booking</td><td>200. The account is switched off, the login stops working at once (every token), the device is cleared so no push reaches it. The coin balance is kept</td></tr>'
          '<tr><td>A paid, confirmed or in-progress booking is still open</td><td>400. Nothing changes. Ask the customer to complete or cancel it first</td></tr>'
          '<tr><td>Someone else&#39;s <code>user_id</code></td><td>400. Nothing changes</td></tr>'
          '<tr><td>An artist calls it</td><td>400 <em>User not found</em>. Artists use <code>DELETE /artists/account/delete/</code></td></tr>'
          '<tr><td>A payment still on its way when the customer deletes</td><td>The money is refunded when it arrives, and the artist is not told about a booking that was never paid</td></tr>'
          '<tr><td>The same call again with the old token</td><td>401, because the account is already off</td></tr></table></div>'
        + G.req_sample(ok, title='Request') + G.resp_sample(ok, title='Response · 200', open_=True)
        + G.resp_sample(open_booking, title='Response · 400, a paid booking is still open')
        + G.resp_sample(not_own, title='Response · 400, not the customer&#39;s own id')
        + G.sample('Response · 401, any later call with the old token', 'HTTP 401\n\n(an authentication error: the token is no longer accepted)', plain=True)
        + G.callout('After a 200 clear the saved tokens and send the customer to the first screen. The customer&#39;s own history is not deleted: if they come back with the same number they see it again, with their coins.'))


def otp_request_card():
    cross = nth('POST', '/auth/phone-otp/request/', 400)
    cross_customer = nth('POST', '/auth/phone-otp/request/', 400, 0, where=body_has(phone_number='+919200000002', role='artist'))
    plain = nth('POST', '/auth/phone-otp/request/', 200, 0)
    artist = nth('POST', '/auth/phone-otp/request/', 200, 1, where=body_has(role='artist'))
    customer = nth('POST', '/auth/phone-otp/request/', 200, 0, where=body_has(phone_number='+919200000002', role='customer'))
    return G.card(
        'POST', '/auth/phone-otp/request/',
        'Same request. Two new behaviours: a number belongs to one role only, and a deleted artist or customer can ask for a code to come back.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('A number already registered as an Artist, asked for as a Customer (or the other way round)', 'Role ignored: the code was sent and the person was signed in to the existing account', '<b>400</b> <em>This mobile number is already registered as an Artist. Please use another mobile number</em> (or <em>…as a Customer…</em>). No code is sent'),
            ('The same number written differently (<code>9876543210</code>, <code>+91 98765 43210</code>, <code>919876543210</code>, <code>0…</code>)', 'Treated as different spellings', 'The same number: the rule applies whichever way it is typed'),
            ('Deleted artist or customer asks with their own role (<code>artist</code> / <code>customer</code>)', '200 but <b>no code was sent</b>, so they could never get back in', '200 and a code is sent. Verifying it brings the same account back'),
            ('Deleted account asks without a role (a plain login)', '200, no code', 'The same: 200, no code. Send the app&#39;s own role from its sign-up / sign-in'),
            ('An account an admin switched off', '200, no code', 'The same: 200, no code, and it can never come back through this flow'),
            ('Same role, or no role, on an active account', 'Code sent', 'The same')])
        + G.h4('Request body <small>unchanged</small>')
        + G.fields([('phone_number', 'string', 'required', 'Indian mobile number.'), ('role', 'string', 'optional', '<code>artist</code> or <code>customer</code>. Send the app&#39;s own role every time.')])
        + G.req_sample(artist, title='Request · a deleted artist') + G.resp_sample(artist, title='Response · 200', open_=True)
        + G.req_sample(customer, title='Request · a deleted customer') + G.resp_sample(customer, title='Response · 200 (the same shape)')
        + G.resp_sample(cross, title='Response · 400, the number belongs to an Artist and was asked for as a Customer')
        + G.resp_sample(cross_customer, title='Response · 400, the number belongs to a Customer and was asked for as an Artist')
        + G.resp_sample(plain, title='Response · 200, but no code is sent for a deleted artist who sent no role',
                        note='The reply is the same on purpose, so nobody can tell from the answer whether a number is registered.')
        + G.callout('Both apps must show the <code>message</code> of the 400, and the sign-up screen should offer the other app&#39;s name. Each app must send its own role here (<code>artist</code> / <code>customer</code>), otherwise a deleted account gets no code.'))


def otp_verify_card():
    back = nth('POST', '/auth/phone-otp/verify/', 200)
    wrong = nth('POST', '/auth/phone-otp/verify/', 400)
    banned = nth('POST', '/auth/phone-otp/verify/', 403)
    return G.card(
        'POST', '/auth/phone-otp/verify/',
        'Same request and the same response shape. A right code from a deleted artist or customer now signs them back in to the same account instead of refusing.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('A deleted artist or customer enters the right code', '403 <em>This account is deactivated</em>', '<b>200</b> with new tokens. It is the <b>same account</b>: same <code>user_id</code>, same profile, documents, packages, reviews and bookings. No second account is created'),
            ('A wrong or old code', '400', 'The same 400. The account stays deleted. A code asked for before the delete cannot be used after it'),
            ('An account an admin switched off', '403 <em>This account is deactivated</em>', 'The same 403, even with a valid code'),
            ('Approval, registration fee and profile', '—', 'Exactly as they were. Nothing is re-approved or reset')])
        + G.h4('After a 200 for a returning artist')
        + '<div class="tw"><table class="flow-table"><tr><th>Field</th><th>State</th></tr>'
          '<tr><td><code>user_id</code></td><td>The same as before the delete</td></tr>'
          '<tr><td>Approval status and registration fee (artists)</td><td>As they were. An approved artist stays approved; a pending one stays pending</td></tr>'
          '<tr><td>Accepting bookings (artists)</td><td><b>OFF</b>. The artist must switch it on again. Until then customers do not see them</td></tr>'
          '<tr><td>Bookings, payments and coins (customers)</td><td>All there, as before the delete</td></tr>'
          '<tr><td>Old tokens</td><td>Dead. Only the tokens in this response work</td></tr></table></div>'
        + G.req_sample(back, title='Request') + G.resp_sample(back, title='Response · 200, the artist is back', open_=True,
                        note='Shown as for any sign-in: <code>access_token</code> and <code>refresh_token</code> are masked here.')
        + G.resp_sample(wrong, title='Response · 400, wrong code') + G.resp_sample(banned, title='Response · 403, account switched off by an admin')
        + G.callout('Treat this like any sign-in: save the tokens and open the app. After a return, check <code>GET /artists/profile/get/</code> and show the &ldquo;bookings are off&rdquo; switch, since the artist has to turn it on.'))


def register_card():
    cross = nth('POST', '/auth/register/', 400)
    return G.card(
        'POST', '/auth/register/',
        'Same request. The password sign-up now follows the same one-number-one-role rule as the OTP sign-up.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('A number already registered as the other role', 'The generic <em>mobile number already exists</em>, and only when typed exactly the same way', '<b>400</b> <em>This mobile number is already registered as an Artist/Customer…</em>, however the number is written'),
            ('A number registered in the same role', '400 <em>mobile number already exists</em>', 'The same'),
            ('A deleted artist&#39;s or customer&#39;s number', '400 <em>mobile number already exists</em>', 'The same. Coming back needs the phone-code flow (the code proves the number); this endpoint cannot do it')])
        + G.req_sample(cross, title='Request') + G.resp_sample(cross, title='Response · 400', open_=True))


def customer_reads_card():
    detail = nth('GET', '/customers/artists/get/', 400)
    create = nth('POST', '/customers/bookings/create/', 400)
    search = nth('GET', '/customers/artists/search/', 200)
    history = nth('GET', '/customers/bookings/get/', 200)
    return G.card(
        'GET', '/customers/artists/get/ · search/ · availability/ · POST /customers/bookings/create/',
        'No change to the requests or to the response shapes. A deleted artist is simply not there for customers any more: not in search, not by id, not by share link, not bookable.',
        'Customer', 'changed',
        G.before_now([
            ('Search and the services list', 'Lists the artist while they are approved and bookings are on', 'No longer lists a deleted artist'),
            ('Artist profile / availability / public share link by id', '200', '400 <em>Artist not found</em>'),
            ('Creating a booking for the artist', '201', '400 <em>Artist not found</em>'),
            ('The customer&#39;s own bookings, history and reviews', '—', '<b>Unchanged.</b> A booking made with an artist who later left stays readable and cancellable')])
        + G.req_sample(detail, title='Request · artist profile') + G.resp_sample(detail, title='Response · 400, the artist has left', open_=True)
        + G.resp_sample(create, title='Response · 400, creating a booking')
        + G.resp_sample(search, title='GET /customers/artists/search/ · the deleted artist is not in the list', keep=['data', 'presentPage', 'totalPage'])
        + G.resp_sample(history, title='GET /customers/bookings/get/ · history still opens', keep=['bookingId', 'statusId', 'totalAmount', 'paymentStatus'])
        + G.callout('A screen that was already open on the artist can fail with this 400. Show the message and go back to the list; there is nothing to retry.'))


def verify_payment_card():
    gone = nth('POST', '/customers/payments/verify/', 400)
    return G.card(
        'POST', '/customers/payments/verify/',
        'Same request. The only new case: the artist deleted their account while the customer was paying. The payment is not kept; it is refunded.',
        'Customer', 'changed',
        G.before_now([
            ('The artist deleted after the customer opened the checkout, then the customer pays', '200 <em>Payment verified successfully</em>, and the money stayed on a booking nobody could accept', '<b>400</b> <em>This artist can no longer accept this booking, so it cannot be paid. You can cancel it.</em> The amount is refunded to the customer; nothing is kept'),
            ('The customer&#39;s app was closed after paying (only the gateway reports it)', 'Same problem', 'The same refund, with no &ldquo;payment received&rdquo; notice to the customer'),
            ('Every other payment, failed payments included', '—', '<b>Unchanged.</b> A failed payment sends no notification to the artist or the customer')])
        + G.req_sample(gone, title='Request') + G.resp_sample(gone, title='Response · 400, refunded', open_=True)
        + G.callout('Show the <code>message</code>, tell the customer the amount is on its way back and offer to cancel the booking. The refund notice arrives as it does for any refund.'))


def build():
    delete, cdelete, otp_request, otp_verify, register = delete_card(), customer_delete_card(), otp_request_card(), otp_verify_card(), register_card()
    reads, pay = customer_reads_card(), verify_payment_card()
    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span class="mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M4 12h10M4 17h16"/></svg></span><span>SUNNDARI API</span></div>
    <nav><a href="#overview">What changed</a><a href="#flow">The flow</a><a href="#app">What the apps do</a><a href="#api">The API</a><a href="#values">Values and messages</a></nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">Frontend integration guide · account delete and return</span>
      <h1>Delete account and come back</h1>
      <p class="sub">An artist or a customer can delete their account and later return with the same phone number, as the same person. One phone number now belongs to one role only. This guide lists only the endpoints this round changes, with the old behaviour next to the new one.</p>
      <div class="meta-row">
        <div class="meta-chip"><span class="k">Base URL</span><span class="v">&#123;BASE_URL&#125;</span></div>
        <div class="meta-chip"><span class="k">Auth</span><span class="v">Bearer JWT</span></div>
        <div class="meta-chip"><span class="k">This round</span><span class="v">2 new · 5 changed</span></div>
        <div class="meta-chip"><span class="k">Breaking</span><span class="v">Only a wrong role on a registered number (now 400)</span></div>
      </div>
    </div>
    <section id="overview">
      <h2>What changed</h2>
      <p class="section-dek">Before, an artist could not leave: there was no delete, a number could be used for either role, and a deactivated account could never get back in. Now the artist can delete from the app, customers stop seeing them, and the same account returns after a phone-code check.</p>
      <div class="tw"><table class="flow-table"><tr><th></th><th>Before</th><th>Now</th></tr>
        <tr><td>Artist deletes the account</td><td>Not available</td><td>Artist app calls <code>DELETE /artists/account/delete/</code>. The account is switched off, not erased</td></tr>
        <tr><td>Customer deletes the account</td><td>Not available</td><td>Customer app calls <code>DELETE /customers/account/delete/</code>. Same: switched off, nothing erased, coins kept</td></tr>
        <tr><td>Open bookings</td><td>—</td><td>Not deletable while a paid, confirmed or in-progress booking is open</td></tr>
        <tr><td>Customers see a deleted artist</td><td>—</td><td>Never: search, profile, availability, share link and booking creation all treat them as not found</td></tr>
        <tr><td>A payment on its way when the artist or the customer deletes</td><td>—</td><td>Refunded, not kept</td></tr>
        <tr><td>Coming back</td><td>Impossible</td><td>Phone code with the app&#39;s own role, then the same account is back (same ids, profile or history, bookings, approval, coins)</td></tr>
        <tr><td>One number, two roles</td><td>The role was ignored on login</td><td>400 naming the role the number already has, on both the phone-code and the password sign-up</td></tr></table></div>
      <div class="callout new"><b class="h">What is kept</b><p>Delete never removes data. The same <code>user_id</code> and artist id, the profile, documents, portfolio, packages, reviews, bookings, payments and the approval status all stay. Bookings are switched OFF on delete and stay OFF after the return, so the artist chooses when to be bookable again. An artist an admin switched off cannot use this to come back.</p></div>
    </section>
    <section id="flow">
      <h2>The flow, step by step</h2>
      <div class="tw"><table class="flow-table"><tr><th>#</th><th>Who</th><th>What</th><th>Call</th></tr>
        <tr><td>1</td><td>Artist</td><td>Taps <em>Delete account</em> and confirms</td><td><code>DELETE /artists/account/delete/?user_id=…</code></td></tr>
        <tr><td>2</td><td>Artist app</td><td>On 200 clears tokens and returns to the first screen. On 400 shows the message (open booking)</td><td>—</td></tr>
        <tr><td>3</td><td>Customer</td><td>No longer sees the artist; their own booking history still works</td><td><code>GET /customers/artists/…</code> · <code>GET /customers/bookings/…</code></td></tr>
        <tr><td>4</td><td>Artist</td><td>Later opens the app, enters the same number and chooses Artist</td><td><code>POST /auth/phone-otp/request/</code> with <code>role: "artist"</code></td></tr>
        <tr><td>5</td><td>Artist</td><td>Enters the code and is signed in to the same account</td><td><code>POST /auth/phone-otp/verify/</code></td></tr>
        <tr><td>6</td><td>Artist</td><td>Sees bookings OFF and turns them on when ready</td><td>the existing accepting-bookings switch</td></tr>
        <tr><td>7</td><td>Customer</td><td>Taps <em>Delete account</em>. On 200 the app signs out; on 400 it shows the message (open booking)</td><td><code>DELETE /customers/account/delete/?user_id=…</code></td></tr>
        <tr><td>8</td><td>Customer</td><td>Later enters the same number and chooses Customer, then the code: signed in to the same account with the history and coins</td><td><code>POST /auth/phone-otp/request/</code> with <code>role: "customer"</code>, then <code>/verify/</code></td></tr></table></div>
    </section>
    <section id="app">
      <h2>What the apps do</h2>
      <ol class="check">
        <li><b>Artist app, settings.</b> Add <em>Delete account</em> with a clear confirmation. Call the delete endpoint with the artist&#39;s own <code>user_id</code>. On 200 sign out locally; on 400 show the <code>message</code>.</li>
        <li><b>Artist app, sign-in and sign-up.</b> Always send <code>role: "artist"</code> to the phone-code request. Without it a deleted artist gets no code.</li>
        <li><b>Artist app, after a return.</b> Treat it as a normal sign-in (profile, onboarding state and approval come from the existing profile calls) and prompt the artist to switch bookings on.</li>
        <li><b>Customer app, settings.</b> Add <em>Delete account</em> with a clear confirmation. Call <code>DELETE /customers/account/delete/</code> with the customer&#39;s own <code>user_id</code>. On 200 sign out locally; on 400 show the <code>message</code>.</li>
        <li><b>Customer app, sign-up and sign-in.</b> Always send <code>role: "customer"</code>; a deleted customer gets no code without it. On the 400 for a number that belongs to an Artist, show the message and suggest another number or the Artist app.</li>
        <li><b>Customer app, artist screens.</b> Handle a 400 <em>Artist not found</em> on an artist that was just listed: show the message and go back.</li>
        <li><b>Customer app, payment.</b> On the 400 <em>This artist can no longer accept this booking…</em> tell the customer the amount is being refunded and offer to cancel the booking.</li>
        <li><b>Both apps.</b> Show the <code>message</code> of every 400 as for every other call.</li>
      </ol>
    </section>
    <section id="api" class="apisec"><h2>The API <span class="count">7</span></h2>{delete}{cdelete}{otp_request}{otp_verify}{register}{reads}{pay}</section>
    <section id="values">
      <h2>Values and messages</h2>
      <div class="tw"><table class="kv">
        <tr><td>Roles on a number</td><td>One number, one role: <code>artist</code> or <code>customer</code>. Written any way (<code>9876543210</code>, <code>+91 98765 43210</code>, <code>919876543210</code>) it is the same number</td></tr>
        <tr><td>Delete</td><td><code>DELETE /artists/account/delete/?user_id=&lt;own id&gt;</code> (artist) · <code>DELETE /customers/account/delete/?user_id=&lt;own id&gt;</code> (customer); error messages reach the app as <code>Value Error &lt;message&gt;</code>, like the other 400s</td></tr>
        <tr><td>Refused (400)</td><td>
          <em>This mobile number is already registered as an Artist. Please use another mobile number</em><br>
          <em>This mobile number is already registered as a Customer. Please use another mobile number</em><br>
          <em>You can only delete your own account</em><br>
          <em>You have bookings that are not finished yet. Complete or cancel them before deleting your account</em><br>
          <em>Artist not found</em> (a customer calling the artist delete, or a customer reaching a deleted artist)<br>
          <em>User not found</em> (an artist calling the customer delete)<br>
          <em>This artist can no longer accept this booking, so it cannot be paid. You can cancel it.</em></td></tr>
        <tr><td>Refused (403)</td><td><em>This account is deactivated</em>: an account an admin switched off, at the code check. A deleted artist or customer who sends no role gets no code, so there is nothing to verify</td></tr>
        <tr><td>Refused (401)</td><td>Any call with a token from before the delete (also after the account has returned)</td></tr>
        <tr><td>Open booking</td><td>Paid <code>pending</code>, <code>confirmed</code> or <code>in_progress</code>, for the artist or the customer. Completed, cancelled, missed and unpaid requests do not block the delete</td></tr>
      </table></div>
    </section>
    <footer>Generated {date.today().isoformat()} · account delete and return · samples recorded from the real server by <code>tests/collect_account_examples.py</code></footer>
  </main>
</div>
"""
    head = ('<title>Account Delete Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{G.CSS}\n</style>\n')
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n'
            + head + '</head><body>\n' + body + '\n</body></html>\n')
    full = re.sub(r'rzp_(?:test|live)_\w+', 'rzp_test_&lt;key_id&gt;', full)
    out = os.path.join(G.ROOT, 'docs', 'sundari-account-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB)')


if __name__ == '__main__':
    build()
