#!/usr/bin/env python3
"""Guide for ONE commit: 7d65f7d, the payout-account notification fix. Same look as the other guides.

    venv/bin/python manage.py test tests.collect_round_examples      # records the real calls (once)
    venv/bin/python docs/tools/build_last_commit_guide.py

Outputs docs/sundari-last-commit-guide.html and docs/tools/_last_commit_fragment.html (for publishing as an Artifact).
"""
import os
from datetime import date

import build_round_guide as G           # reuses the recorded calls and the card/sample helpers

HERE = G.HERE


def payout_card():
    pay = G.calls('PUT', '/artists/payout_account/set/', 200)
    first, same, change = pay[0], pay[1], pay[2]
    notes = G.calls('GET', '/notifications/get_all/', 200)

    def first_notification(call):
        item = G.trim(call['body']['data']['data'][0], ['notificationId', 'type', 'title', 'message', 'isRead', 'createdAt'])
        return {**call, 'body': {**call['body'], 'data': {'data': [item]}}}

    return G.card(
        'PUT', '/artists/payout_account/set/',
        'The request and the response are unchanged. What changed is which notification the artist receives after saving, so the app no longer shows a security alert when nothing was changed.',
        'Artist', 'changed',
        G.before_now([
            ('First save (end of onboarding)', '&ldquo;Payout account updated&rdquo; security notice', 'The <b>welcome</b> notification (&ldquo;Welcome to SUNNDARI!&rdquo;), sent once. No security notice'),
            ('Same details saved again', 'Security notice, and verification reset to pending', 'Nothing is sent and nothing is written, so an admin\'s verification stays as it was'),
            ('A real change (account number, IFSC, holder name or UPI)', 'Security notice', 'Security notice, once. Verification goes back to pending'),
            ('Blank <code>upi_id</code> vs not sent', '—', 'The same: no notice')])
        + G.h4('Request body <small>application/json (unchanged)</small>')
        + G.fields([('account_holder_name', 'string', 'required', 'Name on the account.'), ('bank_account_number', 'string', 'required', '6–30 digits.'),
                    ('ifsc_code', 'string', 'required', 'IFSC code.'), ('upi_id', 'string', 'optional', 'Blank is the same as not sent.')])
        + G.req_sample(first, title='Request · first save') + G.resp_sample(first, open_=True, note='The response is the same for a first save, the same details again and a real change. The difference is the notification below.')
        + G.resp_sample(first_notification(notes[0]), title='GET /notifications/get_all/ right after the first save: the welcome (type <code>generic</code>)',
                        note='Shortened to the fields that matter. It is an ordinary notification; the welcome has no email copy.')
        + G.req_sample(same, title='Request · the same details again') + G.resp_sample(same, title='Response · 200, and no notification is created')
        + G.req_sample(change, title='Request · a real change (new account number)')
        + G.resp_sample(first_notification(notes[1]), title='GET /notifications/get_all/ after the change: the security notice (type <code>payout_account_changed</code>)')
        + G.callout('Rely on the 200 response to confirm the save. Do not wait for a notification: after a first save the artist gets the welcome, and after the same details again they get nothing.'))


def build():
    card = payout_card()
    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span class="mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M4 12h10M4 17h16"/></svg></span><span>SUNNDARI API</span></div>
    <nav><a href="#overview">What changed</a><a href="#api">The API</a><a href="#app">What the app does</a><a href="#values">Notification values</a></nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">Frontend integration guide · last commit only</span>
      <h1>Payout account notifications</h1>
      <p class="sub">Commit <code>7d65f7d</code>: the &ldquo;Payout account updated&rdquo; security notice is sent only when an account the artist already had really changes. One API is affected; nothing else in the app changes.</p>
      <div class="meta-row">
        <div class="meta-chip"><span class="k">Base URL</span><span class="v">&#123;BASE_URL&#125;</span></div>
        <div class="meta-chip"><span class="k">Auth</span><span class="v">Bearer JWT</span></div>
        <div class="meta-chip"><span class="k">This commit</span><span class="v">0 new · 1 changed</span></div>
        <div class="meta-chip"><span class="k">Breaking</span><span class="v">No</span></div>
      </div>
    </div>
    <section id="overview">
      <h2>What changed</h2>
      <p class="section-dek">Before this commit the artist got a security alert (&ldquo;Your payout bank account was changed. If this was not you, contact support.&rdquo;) every time they saved their bank details. That included the very first save during onboarding and saving the same details twice, which looked like an attack that had not happened.</p>
      <div class="tw"><table class="flow-table"><tr><th>Artist action</th><th>Notification now</th></tr>
        <tr><td>Saves bank details for the first time</td><td><span class="badge badge-new">new</span> Welcome to SUNNDARI! (once)</td></tr>
        <tr><td>Saves different details later</td><td>Payout account updated (security notice)</td></tr>
        <tr><td>Saves the same details again</td><td>None</td></tr></table></div>
      <div class="callout new"><b class="h">No app update is required</b><p>Request and response shapes are the same, and the welcome uses the ordinary <code>generic</code> notification type that every app version already displays. The only visible change is the notification list.</p></div>
    </section>
    <section id="api" class="apisec"><h2>The API <span class="count">1</span></h2>{card}</section>
    <section id="app">
      <h2>What the app does</h2>
      <ol class="check">
        <li>Keep the bank form as it is. Confirm the save from the 200 response, not from a notification.</li>
        <li>Show the welcome like any other notification. It has <code>type: generic</code>, the title &ldquo;Welcome to SUNNDARI!&rdquo; and a three-line message.</li>
        <li>If you show a special screen or icon for <code>payout_account_changed</code>, expect it only after a real change.</li>
      </ol>
    </section>
    <section id="values">
      <h2>Notification values</h2>
      <div class="tw"><table class="kv">
        <tr><td>Welcome</td><td>type <code>generic</code> · title <code>Welcome to SUNNDARI!</code></td></tr>
        <tr><td>Welcome message</td><td>Your beauty journey just got bigger! / We're excited to have you on board. Your talent deserves to shine, and we're here to help you connect with clients and grow your makeup business. / Let's create something beautiful together! (three lines separated by new lines)</td></tr>
        <tr><td>Security notice</td><td>type <code>payout_account_changed</code> · title <code>Payout account updated</code> · also sent by email when the artist has an email address</td></tr>
        <tr><td>Verification</td><td>A real change sets the account back to <code>pending</code> for admin verification; saving the same details leaves it as it was</td></tr>
      </table></div>
    </section>
    <footer>Generated {date.today().isoformat()} · commit 7d65f7d · samples recorded from the real server by <code>tests/collect_round_examples.py</code></footer>
  </main>
</div>
"""
    head = ('<title>Payout Notifications Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{G.CSS}\n</style>\n')
    fragment = head + body
    open(os.path.join(HERE, '_last_commit_fragment.html'), 'w', encoding='utf-8').write(fragment)
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n' + head + '</head><body>\n' + body + '\n</body></html>\n')
    out = os.path.join(G.ROOT, 'docs', 'sundari-last-commit-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB)')


if __name__ == '__main__':
    build()
