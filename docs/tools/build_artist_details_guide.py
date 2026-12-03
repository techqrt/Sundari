#!/usr/bin/env python3
"""Guide for ONE change: the customer artist page's new fields and approved-only portfolio. Same look as the other guides.

    venv/bin/python manage.py test tests.collect_artist_details_examples      # records the real calls
    venv/bin/python docs/tools/build_artist_details_guide.py

Outputs docs/sundari-artist-details-guide.html (a plain file; nothing is published).
"""
import json
import os
from datetime import date

import build_round_guide as G

G.CALLS = json.load(open(os.path.join(G.HERE, 'artist_details_examples.json'), encoding='utf-8'))


def only_keys(call, *keys):
    data = call['body']['data']
    return {**call, 'body': {**call['body'], 'data': {k: data[k] for k in keys if k in data}}}


def detail_card():
    no_link, full, bare = G.calls('GET', '/customers/artists/get/', 200)[:3]
    return G.card(
        'GET', '/customers/artists/get/',
        'The artist page gains <code>profile.publicSlug</code>, <code>makeupType</code>, <code>brands</code> and <code>specialities</code>, and its <code>portfolio</code> now holds <b>approved items only</b>.',
        'Customer', 'changed',
        G.before_now([('profile.publicSlug', 'Not sent', 'The share handle, or <code>null</code> until the artist creates a share link'),
                      ('makeupType, brands, specialities', 'Not sent at this level', 'New lists; <code>[]</code> when there is nothing'),
                      ('portfolio', 'Every active item, reviewed or not', '<b>Only items an admin approved</b>')])
        + G.h4('New fields <small>inside <code>data</code></small>')
        + G.fields([
            ('profile.publicSlug', 'string | null', 'always', 'Public page: <code>GET /public/artists/get/?slug=…</code>. Hide the share button when <code>null</code>.'),
            ('makeupType', 'string[]', 'always', 'What the active packages name, once each, A to Z. As typed by the artist.'),
            ('brands', 'string[]', 'always', 'Brands named on the active packages, once each ignoring capital letters, A to Z. Different spellings stay separate.'),
            ('specialities', 'object[]', 'always', '<code>{subCategoryId, name}</code> for each speciality service that is live.'),
            ('packages[].photoUrl', 'string | null', 'as before', 'Each package&#39;s own photo, absolute URL.'),
            ('serviceAreas', 'object[]', 'as before', 'Unchanged: the artist&#39;s active cities with travel charges.')], first='Field')
        + G.req_sample(full, title='Request') + G.resp_sample(full, title='Response · 200', open_=True)
        + G.resp_sample(only_keys(no_link, 'profile'), title='Response · profile of an artist without a share link')
        + G.resp_sample(only_keys(bare, 'packages', 'makeupType', 'brands', 'specialities', 'serviceAreas', 'portfolio'), title='Response · an artist who has added nothing yet'))


def listing_card():
    other, own = G.calls('GET', '/artists/portfolio/get_all/', 200)[:2]
    return G.card(
        'GET', '/artists/portfolio/get_all/',
        'Same fields. Looking at <b>another</b> artist now returns approved items only; the owner still sees every item with its <code>approvalStatusId</code>.',
        'Customer / Artist', 'changed',
        G.before_now([('Another artist&#39;s list', 'Active, processed items', 'Active, processed and <b>approved</b> items'),
                      ('Your own list', 'Everything', 'Everything (unchanged)')])
        + G.req_sample(other, title='Request · someone else') + G.resp_sample(other, title='Response · 200, someone else', open_=True)
        + G.resp_sample(own, title='Response · 200, the owner'))


def public_card():
    page = G.calls('GET', '/public/artists/get/', 200)[0]
    return G.card(
        'GET', '/public/artists/get/', 'The shared page: same fields, approved portfolio only.', 'No login', 'changed',
        G.before_now([('portfolio', 'Every active item', '<b>Approved items only</b>')])
        + G.req_sample(page, title='Request') + G.resp_sample(page, title='Response · 200', open_=True))


def build():
    api = detail_card() + listing_card() + public_card()
    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span>SUNNDARI API</span></div>
    <nav><a href="#app">What the apps do</a><a href="#api">The API</a></nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">App integration guide · artist page</span>
      <h1>Artist details and approved portfolio</h1>
      <p class="sub">The customer artist page returns more about the artist, and other people now see only portfolio items an admin has approved.</p>
    </div>
    <section id="app">
      <h2>What the apps do</h2>
      <ol class="check">
        <li><b>Customer App:</b> read the new lists; show nothing for an empty list and hide sharing when <code>publicSlug</code> is <code>null</code>.</li>
        <li><b>Customer App:</b> an empty <code>portfolio</code> is normal for an artist whose uploads are not reviewed yet. Show an empty state.</li>
        <li><b>Artist App:</b> a new upload is not visible to customers until an admin approves it. Show the item&#39;s review state from <code>approvalStatusId</code> so the artist knows why.</li>
      </ol>
    </section>
    <section id="api" class="apisec"><h2>The API <span class="count">3</span></h2>{api}</section>
    <footer>Generated {date.today().isoformat()} · samples recorded from the real server by <code>tests/collect_artist_details_examples.py</code></footer>
  </main>
</div>
"""
    head = ('<title>Artist Details Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{G.CSS}\n</style>\n')
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n'
            + head + '</head><body>\n' + body + '\n</body></html>\n')
    out = os.path.join(G.ROOT, 'docs', 'sundari-artist-details-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB)')


if __name__ == '__main__':
    build()
