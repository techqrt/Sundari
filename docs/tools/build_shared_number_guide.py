#!/usr/bin/env python3
"""Guide for ONE round of changes: one phone number can be an Artist account AND a Customer account. Same look as the other
guides, old behaviour next to new.

    venv/bin/python manage.py test tests.collect_shared_number_examples      # records the real calls (once)
    venv/bin/python docs/tools/build_shared_number_guide.py

Outputs docs/sundari-shared-number-guide.html (a plain file; nothing is published).
"""
import json
import os
import re
from datetime import date

import build_round_guide as G

HERE = G.HERE
G.CALLS = json.load(open(os.path.join(HERE, 'shared_number_examples.json'), encoding='utf-8'))   # this guide's own recorded calls

ROLE_REQUIRED = 'This mobile number has both an Artist and a Customer account. Please say which one (role)'


def nth(method, path, status, n=0, where=None):
    return G.calls(method, path, status, where)[n]


def body_has(**request):
    return lambda c: all((c.get('request') or {}).get(k) == v for k, v in request.items())


def no_role(c):
    return 'role' not in (c.get('request') or {})


def role_field(extra=''):
    return ('role', 'string', 'optional*', '<code>artist</code> or <code>customer</code>: the app&#39;s own role. <b>Send it on every call</b>. '
            'It is only optional while the number has a single account.' + extra)


def otp_request_card():
    artist = nth('POST', '/auth/phone-otp/request/', 200, 0, where=body_has(role='artist'))
    customer = nth('POST', '/auth/phone-otp/request/', 200, 0, where=body_has(role='customer'))
    ambiguous = nth('POST', '/auth/phone-otp/request/', 400, 0, where=no_role)
    return G.card(
        'POST', '/auth/phone-otp/request/',
        'Same request. One number can now have an Artist account and a Customer account: the code is for the account of the role you send.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('A number already registered as an Artist, asked for as a Customer (or the other way round)', '400 <em>This mobile number is already registered as an Artist/Customer…</em>', '<b>200</b>. The other role gets its <b>own new account</b>; the first account is untouched. The code belongs to the account of the role asked for'),
            ('Same number, same role', 'Code sent, signed in to the account', 'The same'),
            ('Number with <b>both</b> accounts, no <code>role</code> sent', '—', '<b>400</b> <em>This mobile number has both an Artist and a Customer account. Please say which one (role)</em>. No code is sent'),
            ('Number with <b>one</b> account, no <code>role</code> sent', 'Code sent', 'The same. Older app versions keep working'),
            ('The number written differently (<code>9876543210</code>, <code>+91 98765 43210</code>, <code>919876543210</code>)', 'The same number', 'The same number, within a role')])
        + G.h4('Request body <small>unchanged</small>')
        + G.fields([('phone_number', 'string', 'required', 'Indian mobile number.'), role_field()])
        + G.req_sample(artist, title='Request · the Artist app') + G.resp_sample(artist, title='Response · 200', open_=True)
        + G.req_sample(customer, title='Request · the Customer app, same number') + G.resp_sample(customer, title='Response · 200 (the same shape)')
        + G.resp_sample(ambiguous, title='Response · 400, the number has both accounts and no role was sent')
        + G.callout('Each app must send its own <code>role</code> here, on sign-up and on every later sign-in. Both accounts get their own code, their own wrong-attempt count and their own lockout.'))


def otp_verify_card():
    artist = nth('POST', '/auth/phone-otp/verify/', 200, 0, where=body_has(role='artist'))
    customer = nth('POST', '/auth/phone-otp/verify/', 200, 0, where=body_has(role='customer'))
    wrong = nth('POST', '/auth/phone-otp/verify/', 400, 0, where=body_has(role='artist'))
    ambiguous = nth('POST', '/auth/phone-otp/verify/', 400, 0, where=no_role)
    return G.card(
        'POST', '/auth/phone-otp/verify/',
        'Same request and response shape, plus an optional <code>role</code>. The code is checked against the account of that role, and the tokens that come back are for that account only.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('<code>role</code> in the body', 'Not accepted', '<b>New, optional*</b>. Send the app&#39;s own role'),
            ('A code made for the Artist account used for the Customer account', '—', '400 <em>Invalid or expired OTP</em>. The wrong try counts against the Customer account only'),
            ('Number with both accounts, no <code>role</code>', '—', '<b>400</b> <em>This mobile number has both an Artist and a Customer account. Please say which one (role)</em>'),
            ('Number with one account, no <code>role</code>', '200', 'The same'),
            ('Signing in as one role while the other role is signed in', '—', 'Both sessions stay valid. Each role has its own tokens and device token')])
        + G.h4('Request body')
        + G.fields([('phone_number', 'string', 'required', 'The number the code was sent to.'), ('otp', 'string', 'required', 'The 6-digit code.'),
                    role_field(), ('fcm_token', 'string', 'optional', 'This app&#39;s own push token. Stored on this account only (see the values below).')])
        + G.req_sample(artist, title='Request · the Artist app') + G.resp_sample(artist, title='Response · 200, the Artist account', open_=True,
                       note='<code>access_token</code> and <code>refresh_token</code> are masked here, as for any sign-in.')
        + G.req_sample(customer, title='Request · the Customer app, same number') + G.resp_sample(customer, title='Response · 200, the Customer account (a different <code>user_id</code>)')
        + G.resp_sample(wrong, title='Response · 400, wrong code') + G.resp_sample(ambiguous, title='Response · 400, no role on a number with both accounts')
        + G.callout('Save <code>user_id</code> and the tokens from this response: the two accounts have different ones. Never reuse the Artist app&#39;s tokens in the Customer app.'))


def register_card():
    artist = nth('POST', '/auth/register/', 200, 0, where=body_has(role='artist'))
    customer = nth('POST', '/auth/register/', 200, 0, where=body_has(role='customer'))
    duplicate = nth('POST', '/auth/register/', 400)
    return G.card(
        'POST', '/auth/register/',
        'Same request. A number can be registered once per role: the same number may sign up as an Artist and as a Customer, each with its own password.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('A number registered as the other role', '400 <em>This mobile number is already registered as an Artist/Customer…</em>', '<b>200</b>. A separate account is created for this role'),
            ('A number already registered in the <b>same</b> role', '400 <em>mobile number already exists</em>', 'The same, however the number is written. Two requests at the same instant also give one account and one clean 400'),
            ('An email already used by the other role', '400 <em>email already exists</em>', 'The same: <b>an email still belongs to one account</b>')])
        + G.req_sample(artist, title='Request · the Artist app') + G.resp_sample(artist, title='Response · 200', open_=True)
        + G.req_sample(customer, title='Request · the Customer app, same number') + G.resp_sample(customer, title='Response · 200, a separate account')
        + G.resp_sample(duplicate, title='Response · 400, the same role again'))


def login_card():
    artist = nth('POST', '/auth/login/', 200, 0, where=body_has(role='artist'))
    customer = nth('POST', '/auth/login/', 200, 0, where=body_has(role='customer'))
    ambiguous = nth('POST', '/auth/login/', 400)
    return G.card(
        'POST', '/auth/login/',
        'Same request, plus an optional <code>role</code>. With a phone number, the role picks the account; each role has its own password.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('<code>role</code> in the body', 'Not accepted', '<b>New, optional*</b>. Send the app&#39;s own role'),
            ('The Customer password used with <code>role: "artist"</code>', '—', '401 <em>Authentication Error</em>. A password never opens the other role&#39;s account'),
            ('A phone number with both accounts, no <code>role</code>', '—', '<b>400</b> <em>This mobile number has both an Artist and a Customer account. Please say which one (role)</em>'),
            ('A phone number with one account, no <code>role</code>; an email login', '200', 'The same. With an email, a <code>role</code> that does not match the account is a 401')])
        + G.h4('Request body')
        + G.fields([('username', 'string', 'required', 'Email or phone number (a phone number is matched exactly as stored).'), ('password', 'string', 'required', 'This role&#39;s password.'),
                    role_field(), ('fcm_token', 'string', 'optional', 'This app&#39;s own push token.')])
        + G.req_sample(artist, title='Request · the Artist app') + G.resp_sample(artist, title='Response · 200', open_=True)
        + G.req_sample(customer, title='Request · the Customer app, same number') + G.resp_sample(customer, title='Response · 200, the other account')
        + G.resp_sample(ambiguous, title='Response · 400, no role on a number with both accounts'))


def forgot_card():
    ok = nth('POST', '/auth/forgot-password/', 200)
    ambiguous = nth('POST', '/auth/forgot-password/', 400)
    return G.card(
        'POST', '/auth/forgot-password/',
        'Same request, plus an optional <code>role</code>. The code is made for the account of that role only.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('<code>role</code> in the body', 'Not accepted', '<b>New, optional*</b>. The code goes to this role&#39;s account only'),
            ('A phone number with both accounts, no <code>role</code>', '—', '<b>400</b> <em>This mobile number has both an Artist and a Customer account. Please say which one (role)</em>. No code is sent'),
            ('An unknown number, or a role the number has no account in', '200 <em>If the account exists…</em>', 'The same. The answer still does not say whether an account exists')])
        + G.req_sample(ok, title='Request') + G.resp_sample(ok, title='Response · 200', open_=True)
        + G.resp_sample(ambiguous, title='Response · 400, no role on a number with both accounts'))


def reset_card():
    ok = nth('POST', '/auth/reset-password/', 200)
    ambiguous = nth('POST', '/auth/reset-password/', 400)
    return G.card(
        'POST', '/auth/reset-password/',
        'Same request, plus an optional <code>role</code>. Only that role&#39;s password changes and only that role is signed out.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('<code>role</code> in the body', 'Not accepted', '<b>New, optional*</b>. Send the same role as in <code>forgot-password</code>'),
            ('Resetting the Customer password', '—', 'The Artist account&#39;s password and session are <b>not</b> touched'),
            ('A phone number with both accounts, no <code>role</code>', '—', '<b>400</b> <em>This mobile number has both an Artist and a Customer account. Please say which one (role)</em>')])
        + G.req_sample(ok, title='Request') + G.resp_sample(ok, title='Response · 200', open_=True)
        + G.resp_sample(ambiguous, title='Response · 400, no role on a number with both accounts'))


def contact_card():
    ok = nth('POST', '/users/contact/change/request/', 200)
    taken = nth('POST', '/users/contact/change/request/', 400)
    return G.card(
        'POST', '/users/contact/change/request/ · /users/contact/change/verify/',
        'Same requests. A phone number is refused only when another account <b>in the same role</b> uses it.',
        'Artist + Customer', 'changed',
        G.before_now([
            ('An Artist changes to a number a Customer has (or the other way round)', '400 <em>mobile number already exists</em>', '<b>200</b>. The code goes to the new number and the change completes when it is entered'),
            ('A number another account in the <b>same</b> role has, in any spelling', '400 only when typed exactly the same', '<b>400</b> <em>mobile number already exists</em>, whichever way it is written. Checked again when the code is confirmed')])
        + G.req_sample(ok, title='Request · an Artist asks for a number a Customer holds') + G.resp_sample(ok, title='Response · 200', open_=True)
        + G.resp_sample(taken, title='Response · 400, another Artist has that number'))


def build():
    cards = [otp_request_card(), otp_verify_card(), register_card(), login_card(), forgot_card(), reset_card(), contact_card()]
    api = ''.join(cards)
    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span class="mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M4 12h10M4 17h16"/></svg></span><span>SUNNDARI API</span></div>
    <nav><a href="#overview">What changed</a><a href="#flow">The flow</a><a href="#app">What the apps do</a><a href="#api">The API</a><a href="#values">Values and messages</a></nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">Frontend integration guide · one number, two roles</span>
      <h1>One phone number, an Artist and a Customer</h1>
      <p class="sub">The same phone number can now be an Artist account and a Customer account. They are two separate accounts: their own profile, password, sign-in, tokens, push token and notifications. This guide lists only the endpoints this round changes, with the old behaviour next to the new one.</p>
      <div class="meta-row">
        <div class="meta-chip"><span class="k">Base URL</span><span class="v">&#123;BASE_URL&#125;</span></div>
        <div class="meta-chip"><span class="k">Auth</span><span class="v">Bearer JWT</span></div>
        <div class="meta-chip"><span class="k">This round</span><span class="v">0 new · 7 changed</span></div>
        <div class="meta-chip"><span class="k">Breaking</span><span class="v">Only a number with both accounts and no <code>role</code> sent (now 400)</span></div>
      </div>
    </div>
    <section id="overview">
      <h2>What changed</h2>
      <p class="section-dek">Before, one number could belong to one role only: registering as the other role was refused. Now one number can hold one Artist account and one Customer account. A second account in the <em>same</em> role is still refused.</p>
      <div class="tw"><table class="flow-table"><tr><th>Number already has</th><th>Registers as</th><th>Now</th></tr>
        <tr><td>nothing</td><td>Artist or Customer</td><td>Allowed</td></tr>
        <tr><td>an Artist</td><td>Customer</td><td><b>Allowed</b> (was refused)</td></tr>
        <tr><td>a Customer</td><td>Artist</td><td><b>Allowed</b> (was refused)</td></tr>
        <tr><td>an Artist</td><td>Artist</td><td>Refused: already exists</td></tr>
        <tr><td>a Customer</td><td>Customer</td><td>Refused: already exists</td></tr>
        <tr><td>an Artist and a Customer</td><td>either role again</td><td>Refused for that role</td></tr></table></div>
      <div class="callout new"><b class="h">The accounts never mix</b><p>Each account has its own <code>user_id</code>, tokens, password, wrong-code count and lockout, deleted or switched-off state, device (push) token and notifications. Signing in, resetting a password, refreshing a token or deleting the account in one role never changes the other. A push or an email for the Artist account never reaches the Customer account.</p></div>
      <div class="callout"><b class="h">One thing is not shared</b><p>An <em>email</em> still belongs to one account. The same email cannot be used for both an Artist and a Customer account.</p></div>
    </section>
    <section id="flow">
      <h2>The flow, step by step</h2>
      <div class="tw"><table class="flow-table"><tr><th>#</th><th>Who</th><th>What</th><th>Call</th></tr>
        <tr><td>1</td><td>Artist app</td><td>Signs up with the number and gets a code</td><td><code>POST /auth/phone-otp/request/</code> with <code>role: "artist"</code></td></tr>
        <tr><td>2</td><td>Artist app</td><td>Enters the code, with its own push token</td><td><code>POST /auth/phone-otp/verify/</code> with <code>role: "artist"</code></td></tr>
        <tr><td>3</td><td>Customer app</td><td>Signs up with the <b>same number</b>, as a Customer, and gets a code of its own</td><td><code>POST /auth/phone-otp/request/</code> with <code>role: "customer"</code></td></tr>
        <tr><td>4</td><td>Customer app</td><td>Enters the code, with its own push token. A different account, <code>user_id</code> and tokens come back</td><td><code>POST /auth/phone-otp/verify/</code> with <code>role: "customer"</code></td></tr>
        <tr><td>5</td><td>Either app</td><td>Every later sign-in, password login and password reset carries the app&#39;s own <code>role</code></td><td>the endpoints below</td></tr></table></div>
    </section>
    <section id="app">
      <h2>What the apps do</h2>
      <ol class="check">
        <li><b>Both apps, always send <code>role</code>.</b> Artist app sends <code>"artist"</code>, Customer app sends <code>"customer"</code>, on <b>phone-code request and verify, password login, forgot-password and reset-password</b> (sign-up already sends it). A number with only one account still works without it, but the moment the other app registers the same number, a call without <code>role</code> gets a 400.</li>
        <li><b>Both apps, the 400.</b> Show the <code>message</code> as for every other 400. If it says <em>Please say which one (role)</em>, the app forgot to send its role: fix it in the app, do not ask the user.</li>
        <li><b>Both apps, the password sign-up screen.</b> No special handling when the number belongs to the other app: it now succeeds. The existing <em>mobile number already exists</em> 400 now means &ldquo;you already have an account in this app&rdquo;: offer sign-in instead.</li>
        <li><b>Both apps, push token.</b> Send this app&#39;s own FCM token as <code>fcm_token</code> at every sign-in, as now. Each account keeps its own. Clearing it (an empty <code>fcm_token</code> on profile update) clears only this app&#39;s account.</li>
        <li><b>Both apps, saved sessions.</b> Keep the tokens and <code>user_id</code> per app. They are different for the two accounts and must never be shared.</li>
        <li><b>Change phone number screens.</b> No change in the calls. A number the other app&#39;s account uses is now accepted.</li>
      </ol>
    </section>
    <section id="api" class="apisec"><h2>The API <span class="count">7</span></h2>{api}</section>
    <section id="values">
      <h2>Values and messages</h2>
      <div class="tw"><table class="kv">
        <tr><td><code>role</code></td><td><code>artist</code> or <code>customer</code>. *Optional only while the number has a single account. Not accepted: <code>admin</code></td></tr>
        <tr><td>Refused (400)</td><td>
          <em>{ROLE_REQUIRED}</em><br>
          <em>The mobile number already exists, please provide another mobile number</em> (the same role already has it)<br>
          <em>The email already exists, please provide another email</em> (an email is one account)<br>
          <em>Invalid or expired OTP</em> (wrong code, or a code made for the other role)</td></tr>
        <tr><td>Refused (401)</td><td><em>Authentication Error</em>: a wrong password, a password of the other role, or a role that does not match the account</td></tr>
        <tr><td>Refused (403)</td><td><em>This account is deactivated</em> (an account an admin switched off) and the 30-minute lockout after five wrong codes. Each applies to that role&#39;s account only</td></tr>
        <tr><td>Push token</td><td>One per account: the latest sign-in on that account wins, as before. Two accounts never share a token unless both apps register the very same one, in which case the last sign-in keeps it</td></tr>
        <tr><td>Phone number spelling</td><td><code>9876543210</code>, <code>+91 98765 43210</code>, <code>919876543210</code> are one number for the code sign-up and the number-change checks. Password login matches the number exactly as it was saved</td></tr>
      </table></div>
    </section>
    <footer>Generated {date.today().isoformat()} · one number, two roles · samples recorded from the real server by <code>tests/collect_shared_number_examples.py</code></footer>
  </main>
</div>
"""
    head = ('<title>Shared Number Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{G.CSS}\n</style>\n')
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n'
            + head + '</head><body>\n' + body + '\n</body></html>\n')
    full = re.sub(r'rzp_(?:test|live)_\w+', 'rzp_test_&lt;key_id&gt;', full)
    out = os.path.join(G.ROOT, 'docs', 'sundari-shared-number-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB)')


if __name__ == '__main__':
    build()
