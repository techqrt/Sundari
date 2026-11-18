#!/usr/bin/env python3
"""Builds the "what changed in this round" guide: every new and changed API with a real request and response.

    venv/bin/python manage.py test tests.collect_round_examples      # records real calls -> docs/tools/round_examples.json
    venv/bin/python docs/tools/build_round_guide.py

Outputs
  docs/sundari-round-guide.html          complete static page
  docs/tools/_round_fragment.html        the same page without <html>/<body>, for publishing as an Artifact

Look and feel is the existing guide's (guide_style.css / guide_script.js). Every request/response sample comes from the
recorded calls, so it is what the server really returned; trimmed lists are marked as trimmed.
"""
import html
import json
import os
import re
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..', '..'))
CALLS = json.load(open(os.path.join(HERE, 'round_examples.json'), encoding='utf-8'))
CSS = open(os.path.join(HERE, 'guide_style.css'), encoding='utf-8').read()
JS = open(os.path.join(HERE, 'guide_script.js'), encoding='utf-8').read()
esc = html.escape


# ───────────────────────── picking real examples ─────────────────────────
def calls(method, path, status=None, where=None):
    found = [c for c in CALLS if c['method'] == method and c['path'] == path and (status is None or c['status'] == status)]
    return [c for c in found if where is None or where(c)]


def one(method, path, status=None, where=None, nth=0):
    found = calls(method, path, status, where)
    if len(found) <= nth:
        raise SystemExit(f'no recorded call: {method} {path} {status} #{nth}')
    return found[nth]


def trim(value, keep=None, list_cap=3, notes=None):
    """A copy of a response body for display: only `keep` keys of a dict (None = all), long lists cut to list_cap."""
    notes = notes if notes is not None else []
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if keep is not None and k not in keep:
                continue
            out[k] = trim(v, None, list_cap, notes)
        return out
    if isinstance(value, list):
        if len(value) > list_cap:
            notes.append(f'a list of {len(value)} items is shown with its first {list_cap}')
        return [trim(v, None, list_cap, notes) for v in value[:list_cap]]
    return value


def mask(text):
    return re.sub(r'eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+', '<jwt>', text)


_TOKEN = re.compile(r'("(?:\\.|[^"\\])*")(\s*:)?')


def hl(text):
    def repl(m):
        return f'<span class="k">{m.group(1)}</span>{m.group(2)}' if m.group(2) else f'<span class="s">{m.group(1)}</span>'
    return _TOKEN.sub(repl, esc(text, quote=False))


def sample(title, text, open_=False, plain=False, note=None):
    body = esc(text, quote=False) if plain else hl(text)
    extra = f'<p class="ep-who">{note}</p>' if note else ''
    return f'<details class="sample"{" open" if open_ else ""}><summary>{title}</summary><pre class="code">{body}</pre>{extra}</details>'


def req_sample(c, title='Request', who=None):
    method, path = c['method'], c['path']
    qs = ''
    if c.get('params'):
        qs = '?' + '&'.join(f'{k}={v}' for k, v in c['params'].items())
    elif c.get('query'):
        qs = '?' + c['query']
    lines = [f'{method} {path}{qs}']
    if who != 'none':
        lines.append('Authorization: Bearer <access_token>')
    body = c.get('request')
    if body is not None and c['method'] != 'GET':
        multipart = c.get('format') == 'multipart'
        lines.append('Content-Type: ' + ('multipart/form-data' if multipart else 'application/json'))
        lines.append('')
        if multipart:
            lines += [f'{k} = {v}' for k, v in body.items()]
        else:
            lines.append(json.dumps(body, indent=2, ensure_ascii=False))
    return sample(title, mask('\n'.join(lines)), plain=True)


def resp_sample(c, title=None, keep=None, list_cap=3, open_=False, note=None):
    notes = []
    if c['body'] is None:
        text = f'HTTP {c["status"]}\nContent-Type: {c["type"]}\n\n(the image bytes)'
        return sample(title or f'Response · {c["status"]}', text, plain=True, open_=open_, note=note)
    body = c['body']
    if keep is not None and isinstance(body.get('data'), dict):
        body = {**body, 'data': trim(body['data'], keep, list_cap, notes)}
    else:
        body = trim(body, None, list_cap, notes)
    extra = note or ''
    if notes:
        extra += (' ' if extra else '') + 'Shortened for reading: ' + '; '.join(sorted(set(notes))) + '.'
    cache = f'\nCache-Control: {c["cache"]}' if c.get('cache') else ''
    text = mask(f'HTTP {c["status"]}{cache}\n\n' + json.dumps(body, indent=2, ensure_ascii=False))
    label = title or ('Response · ' + str(c['status']) + (' success' if c['status'] < 300 else ' refused'))
    return sample(label, text, open_=open_, note=extra or None)


# ───────────────────────── page parts ─────────────────────────
def slug(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')


def chip(role):
    cls = {'Artist': 'artist', 'Customer': 'customer', 'Admin': 'admin'}.get(role.split(' ')[0], 'any')
    return f'<span class="chip chip-{cls}">{esc(role)}</span>'


def card(method, path, summary, who, kind, body_html, multipart=False, breaking=False, anchor=None):
    tags = [chip(who), '<span class="badge badge-new">new</span>' if kind == 'new' else '<span class="badge badge-chg">changed</span>']
    if breaking:
        tags.append('<span class="badge badge-brk">breaking</span>')
    if multipart:
        tags.append('<span class="badge badge-mp">multipart</span>')
    anchor = anchor or slug(method + ' ' + path)
    search = esc((method + ' ' + path + ' ' + re.sub(r'<[^>]+>', ' ', summary)).lower())
    return (f'<div class="endpoint{" is-new" if kind == "new" else ""}" id="{anchor}" data-search="{search}">'
            f'<div class="ep-head"><span class="verb v-{method.lower()}">{method}</span><span class="ep-path">{esc(path)}</span>'
            f'<span class="ep-tags">{"".join(tags)}</span></div><div class="ep-body"><p class="ep-summary">{summary}</p>{body_html}</div></div>')


def before_now(rows):
    """rows: (what, before, now)"""
    body = ''.join(f'<tr><td>{w}</td><td>{b}</td><td>{n}</td></tr>' for w, b, n in rows)
    return f'<div class="callout warn"><b class="h">Old behaviour → new behaviour</b></div><div class="tw"><table class="flow-table"><tr><th>What</th><th>Before</th><th>Now</th></tr>{body}</table></div>'


def fields(rows, first='Field'):
    body = ''.join(f'<tr><td class="fname">{esc(n)}</td><td class="ftype">{esc(t)}</td><td class="freq">{r}</td><td class="fdesc">{d}</td></tr>' for n, t, r, d in rows)
    return f'<div class="tw"><table class="fields"><tr><th>{first}</th><th>Type</th><th>Required</th><th>Notes</th></tr>{body}</table></div>'


def h4(text):
    return f'<h4 class="sub">{text}</h4>'


def callout(text, kind=''):
    return f'<div class="callout {kind}"><p>{text}</p></div>'


# ───────────────────────── the NEW endpoints ─────────────────────────
def new_endpoints():
    out = []
    slots_req = one('GET', '/artists/availability/slots/')
    out.append(card(
        'GET', '/artists/availability/slots/',
        'Your own day as customers see it. The artist app shows exactly the times a customer can book, from the server, so the two apps can never disagree. '
        'It is the same code as the customer availability call (<a href="#get-customers-artists-availability">changed, below</a>).',
        'Artist', 'new',
        h4('Query parameters') + fields([
            ('booking_date', 'string dd-mm-yy', 'required', 'The day to look at.'),
            ('package_id', 'integer', 'optional', 'One of your packages: availableSlots then fit that package\'s length.'),
            ('addon_ids', 'string', 'optional', 'Comma-separated add-on ids that go with the package (they add to its length), e.g. <code>3,7</code>.'),
            ('location_type_id', 'integer', 'optional', 'Home Visit adds your travel and return buffers around each slot.')])
        + req_sample(slots_req) + resp_sample(slots_req, keep=None, list_cap=3, open_=True,
                                              note='<code>availableSlots</code> is every start time (every 30 minutes) that can be booked right now. Show these; do not work out your own. The response is never cached (<code>Cache-Control: no-store</code>).')))

    pin = one('PUT', '/artists/bookings/start_pin/request/', 200)
    pin_home = one('PUT', '/artists/bookings/start_pin/request/', 400)
    out.append(card(
        'PUT', '/artists/bookings/start_pin/request/',
        'In-Salon bookings only. The artist taps <b>Start Service</b> once the customer is there; the server makes the Start Service PIN and notifies the customer, '
        'who reads it out (<code>GET /customers/bookings/start_pin/</code>). The artist then enters it with <code>start_pin/verify</code>. An In-Salon booking has no On My Way or Arrived step.',
        'Artist', 'new',
        h4('Request body <small>application/json</small>') + fields([('booking_id', 'integer', 'required', 'Your confirmed In-Salon booking.')])
        + req_sample(pin) + resp_sample(pin, open_=True) + resp_sample(pin_home, title='Response · 400 refused (a Home Visit booking)')
        + h4('Other refusals (all HTTP 400, <code>message</code> starts with “Value Error ”)')
        + '<div class="tw"><table class="kv"><tr><td>Booking not confirmed</td><td>Booking must be confirmed to start the service</td></tr>'
          '<tr><td>More than 2 hours early</td><td>The service can only be started within 2 hours of the booking start time</td></tr>'
          '<tr><td>Asked again within a minute</td><td>A code was just sent; please wait a minute before requesting another (the PIN itself is kept, only the notification is re-sent after a minute)</td></tr>'
          '<tr><td>Past the missed deadline</td><td>This booking has expired and cannot be updated</td></tr></table></div>'))

    up = one('PUT', '/artists/bookings/completion_proof/upload/', 200)
    gate = one('PUT', '/artists/bookings/completion_pin/request/', 400)
    out.append(card(
        'PUT', '/artists/bookings/completion_proof/upload/',
        'The photo of the finished service. Take it with the camera while the service is in progress and upload it <b>before</b> tapping Complete service: '
        '<code>completion_pin/request</code> and <code>completion_pin/verify</code> are refused until a photo exists. Uploading again replaces the photo. '
        'The server stores it privately as a small WebP with no location or camera data.',
        'Artist', 'new',
        h4('Request body <small>multipart/form-data</small>') + fields([
            ('booking_id', 'integer', 'required', 'Your booking, which must be <b>in progress</b>.'),
            ('photo', 'file', 'required', 'JPEG, PNG, WebP, HEIC or similar, up to 25 MB and 60 megapixels. No need to shrink it on the phone.')])
        + req_sample(up) + resp_sample(up, open_=True)
        + resp_sample(gate, title='What happens without the photo: completion_pin/request → 400')
        + h4('Refusals (HTTP 400)')
        + '<div class="tw"><table class="kv"><tr><td>Booking not in progress</td><td>A completion photo can only be added while the service is in progress</td></tr>'
          '<tr><td>No file sent</td><td>A file is required to create a portfolio item</td></tr>'
          '<tr><td>Not your booking</td><td>Booking not found</td></tr>'
          '<tr><td>Image too big</td><td>The image is too large (60 megapixels maximum). Please choose a smaller photo</td></tr></table></div>'
        + callout('The server cannot tell a camera shot from a gallery picture. “Camera only” is the app\'s rule: open the camera directly and do not offer the gallery.'),
        multipart=True))

    art = one('GET', '/customers/bookings/completion_proof/file/', 200)
    nope = one('GET', '/customers/bookings/completion_proof/file/', 400)
    for who, path, role in (('artist', '/artists/bookings/completion_proof/file/', 'Artist'), ('customer', '/customers/bookings/completion_proof/file/', 'Customer')):
        out.append(card(
            'GET', path,
            f'The completion photo of a booking, as the image itself. Private: only the booking\'s artist and the booking\'s customer can open it. '
            f'It is an authenticated route: fetch it with the Bearer header and show the bytes (the booking response gives the exact route in <code>completionProof.url</code>).',
            role, 'new',
            h4('Query parameters') + fields([('booking_id', 'integer', 'required', 'A booking that has a completion photo.')])
            + f'<details class="sample" open><summary>Request</summary><pre class="code">GET {path}?booking_id=1\nAuthorization: Bearer &lt;access_token&gt;</pre></details>'
            + resp_sample(art, title='Response · 200 success', open_=True, note='Content-Type is <code>image/webp</code>.')
            + resp_sample(nope, title='Response · 400 (someone else\'s booking, or no photo yet)')))
    return out


# ───────────────────────── the CHANGED endpoints ─────────────────────────
def changed_endpoints():
    out = []
    # ---- sign-in endpoints (R4)
    phone = one('POST', '/auth/phone-otp/verify/')
    login = one('POST', '/auth/login/')
    refresh = one('POST', '/auth/token/refresh/')
    for method, path, ex, extra in (
            ('POST', '/auth/phone-otp/verify/', phone, ''), ('POST', '/auth/email-otp/verify/', None, ''),
            ('POST', '/auth/login/', login, ''), ('POST', '/auth/google/', None, ''), ('POST', '/auth/token/refresh/', refresh, '')):
        sample_block = (req_sample(ex, who='none') + resp_sample(ex, keep=['user_id', 'name', 'role', 'fcm_token'],
                                                                  note='Only the fields that matter here are shown; <code>access_token</code> and <code>refresh_token</code> are unchanged.')) if ex else \
            callout('Same body and response as <a href="#post-auth-login">login</a>; only the optional <code>fcm_token</code> is new.')
        out.append(card(
            method, path, 'Every way of signing in now takes the device\'s push token, so the server can notify the artist whichever way they signed in.',
            'Public' if 'refresh' not in path else 'Any signed-in', 'changed',
            before_now([('<code>fcm_token</code>', 'Only sent at sign-up or through profile update; 18 of 27 production artists had none and could never be pushed to',
                         'Optional string on every sign-in call. The server saves it for this user and removes it from anyone else who had it (one token, one owner)'),
                        ('Missing or blank token', '—', 'Ignored: the saved token is kept')])
            + h4('Request body <small>new field</small>') + fields([('fcm_token', 'string', 'optional', 'The device\'s current Firebase token. Send it at every sign-in and whenever Firebase rotates it.')])
            + sample_block))

    # ---- artist profile (R9, R15)
    upd = one('PUT', '/artists/profile/update/', 200)
    bad_exp = one('PUT', '/artists/profile/update/', 400, where=lambda c: 'experience_range' in (c['request'] or {}))
    bad_types = one('PUT', '/artists/profile/update/', 400, where=lambda c: 'profile_types' in (c['request'] or {}))
    out.append(card(
        'PUT', '/artists/profile/update/', 'Experience is now one of five fixed ranges, and an artist can be Freelance, In-Studio or both.',
        'Artist', 'changed',
        before_now([('Experience', '<code>years_experience</code>, a plain number', '<code>experience_range</code>, one of <code>0-1</code> <code>1-3</code> <code>3-5</code> <code>5-10</code> <code>10+</code>, shown exactly as chosen. <code>years_experience</code> still works for older app versions; if both are sent, the range wins'),
                    ('Work type', '<code>profile_type</code>, one value', '<code>profile_types</code>, a list of one or both of <code>freelance</code> and <code>studio</code>. <code>profile_type</code> still works for older app versions; if both are sent, the list wins. <code>profileType</code> in responses is the first of the list')])
        + h4('Request body <small>new fields (all other fields unchanged)</small>') + fields([
            ('experience_range', 'string', 'optional', 'One of <code>0-1</code>, <code>1-3</code>, <code>3-5</code>, <code>5-10</code>, <code>10+</code>.'),
            ('profile_types', 'array of string', 'optional', '1 or 2 items from <code>freelance</code>, <code>studio</code>; each at most once.')])
        + req_sample(upd) + resp_sample(upd)
        + resp_sample(bad_exp, title='Refused · a value that is not one of the five ranges') + resp_sample(bad_types, title='Refused · the same work type twice')))

    prof = one('GET', '/artists/profile/get/')
    out.append(card(
        'GET', '/artists/profile/get/', 'Your own profile returns the two new fields. The admin review screens (<code>GET /admin-panel/artists/review_queue/get_all/</code> and <code>GET /admin-panel/artists/review/get/</code>) return the same two fields.', 'Artist', 'changed',
        before_now([('Experience', '<code>yearsExperience</code> only', '<code>experienceRange</code> added: one of the five ranges, or <code>null</code> until the artist picks one (then show <code>yearsExperience</code>)'),
                    ('Work type', '<code>profileType</code> only', '<code>profileTypes</code> added: array of <code>freelance</code> / <code>studio</code>; <code>profileType</code> is its first item')])
        + req_sample(prof) + resp_sample(prof, keep=['artistId', 'profileType', 'profileTypes', 'bio', 'yearsExperience', 'experienceRange', 'profilePhotoUrl', 'isAcceptingBookings'], open_=True,
                                         note='Only the fields that matter here are shown; the rest of the profile is unchanged.')))

    page = one('GET', '/customers/artists/get/')
    page_profile = {**page, 'body': {**page['body'], 'data': {'profile': trim(page['body']['data']['profile'], ['artistId', 'name', 'profileType', 'profileTypes', 'yearsExperience', 'experienceRange']),
                                                              'salonAddresses': page['body']['data'].get('salonAddresses', [])[:1], 'portfolio': page['body']['data'].get('portfolio', [])[:1]}}}
    out.append(card(
        'GET', '/customers/artists/get/', 'The artist page a customer sees. Also changed: <code>GET /public/artists/get/</code> (the shared public page) returns the same two profile fields.',
        'Customer', 'changed',
        before_now([('<code>profile</code>', 'No experience range, one work type', '<code>experienceRange</code> and <code>profileTypes</code> added'),
                    ('<code>portfolio</code>', 'Every active item', 'A video appears only once it is <b>ready</b> (see portfolio upload). Images are always ready')])
        + req_sample(page) + resp_sample(page_profile, keep=None, open_=True, note='<code>profile</code>, <code>salonAddresses</code> and <code>portfolio</code> are shown trimmed to the parts this round touched.')))

    srch = one('GET', '/customers/artists/search/')
    srch_body = {**srch, 'body': {**srch['body'], 'data': {**srch['body']['data'], 'data': [trim(srch['body']['data']['data'][0], ['artistId', 'name', 'bio', 'city', 'yearsExperience', 'experienceRange', 'profileType'])]}}}
    out.append(card(
        'GET', '/customers/artists/search/', 'Each artist in the list also carries <code>experienceRange</code>.', 'Customer', 'changed',
        before_now([('Each list item', '<code>yearsExperience</code> only', '<code>experienceRange</code> added (<code>null</code> until the artist picks one)')])
        + req_sample(srch) + resp_sample(srch_body, note='Only the fields that matter here are shown for the artist.')))

    # ---- images (R2) and video (R3)
    photo = one('PUT', '/artists/profile/photo/upload/')
    out.append(card(
        'PUT', '/artists/profile/photo/upload/',
        'Photos are accepted at phone-original size and the server shrinks them. The same applies to the cover photo, <code>PUT /artists/packages/photo/upload/</code>, portfolio images and the completion photo.',
        'Artist', 'changed',
        before_now([('Size limit', 'About 5 MB; the app had to compress first', '<b>25 MB</b> and <b>60 megapixels</b> accepted as sent. These limits only protect the server; the app does not need to compress'),
                    ('Stored file', 'The uploaded file as sent', 'A small <b>WebP</b>, longest side at most 4096 px (phone photos are not resized), quality 82, colours converted to sRGB, <b>no location or camera data</b>. The URL ends in <code>.webp</code>'),
                    ('Formats', 'JPEG, PNG, WebP', 'JPEG, PNG, WebP, and phone formats such as HEIC; transparency is kept'),
                    ('Too big', 'Refused', 'Refused with “The image is too large (60 megapixels maximum). Please choose a smaller photo”')])
        + h4('Request body <small>multipart/form-data (unchanged)</small>')
        + fields([('profile_photo', 'file', 'optional', 'Profile picture.'), ('cover_photo', 'file', 'optional', 'Cover picture.')])
        + req_sample(photo) + resp_sample(photo)
        + callout('Cached copies of old photos keep working. Anything uploaded from now on has a <code>.webp</code> URL; nothing in the app should assume a <code>.jpg</code> extension.', 'new'),
        multipart=True))

    pcr = one('POST', '/artists/portfolio/create/')
    plist = one('GET', '/artists/portfolio/get_all/')
    plist_body = {**plist, 'body': {**plist['body'], 'data': {**plist['body']['data'], 'data': [plist['body']['data']['data'][0]]}}}
    out.append(card(
        'POST', '/artists/portfolio/create/',
        'Images are optimised like every other photo. Videos are shrunk on the server in the background (H.264 + AAC MP4, 1080 px on the short side) once ffmpeg is installed there; until then the old rules apply.',
        'Artist', 'changed',
        before_now([('Response <code>data</code>', '<code>{"portfolio_id"}</code>', '<code>{"portfolio_id", "processing_status"}</code>: <code>ready</code> for images (and for videos until the server has ffmpeg), <code>pending</code> for a video that is being processed'),
                    ('Video limits', '50 MB', 'With processing on: up to <b>300 MB</b> and <b>90 seconds</b>, any phone video (MP4, MOV, M4V, 3GP, WebM). The result is far smaller. Without ffmpeg on the server: still 50 MB, stored as sent'),
                    ('Customers', 'See every active item', 'Never see a video that is still processing or failed')])
        + h4('Request body <small>multipart/form-data (unchanged)</small>')
        + fields([('media_type', 'string', 'required', '<code>image</code> or <code>video</code>.'), ('sub_category_id', 'integer', 'required', 'A service the artist offers.'),
                  ('file', 'file', 'required', 'The picture or video.'), ('is_work_sample', 'boolean', 'optional', 'Unchanged: up to 5 images kept for admin review.'), ('caption', 'string', 'optional', 'Unchanged.')])
        + req_sample(pcr) + resp_sample(pcr, open_=True, note='Real response for an image. For a video on a server with ffmpeg the message is “Video uploaded; it is being processed” and <code>processing_status</code> is <code>pending</code> (shape from the code; not recorded here, because ffmpeg is not installed where the examples were captured).')
        + h4('Then poll the list: <code>GET /artists/portfolio/get_all/</code> (changed)')
        + fields([('processingStatus', 'string', 'always', '<code>pending</code> → <code>processing</code> → <code>ready</code>, or <code>failed</code>. Images and older items are always <code>ready</code>.'),
                  ('processingError', 'string or null', 'always', 'Plain-language reason when <code>failed</code>; show it to the artist.'),
                  ('posterUrl', 'string or null', 'always', 'Still frame of a video (for the grid thumbnail).'),
                  ('durationSeconds', 'integer or null', 'always', 'Length of a video.')])
        + resp_sample(plist_body, title='GET /artists/portfolio/get_all/ · response', note='The artist sees their own items in every status; a customer sees only <code>ready</code> ones. A stuck job is retried automatically every few minutes.'),
        multipart=True))

    # ---- availability, booking create, reschedule (R5, R7, R8)
    av_plain, av_home = calls('GET', '/customers/artists/availability/')[0], calls('GET', '/customers/artists/availability/')[1]
    out.append(card(
        'GET', '/customers/artists/availability/',
        'The day\'s free times, worked out by the server. Stop computing slots in the app: show <code>availableSlots</code>. For a Home Visit, back-to-back visits are treated as one trip.',
        'Customer', 'changed',
        before_now([('Start times', 'The app worked slots out from <code>workingWindow</code>, <code>bookedRanges</code> and <code>blockedRanges</code>', '<code>availableSlots</code>: the exact start times the server will accept, every <b>30 minutes</b> (:00 and :30)'),
                    ('Fit to the service', 'Not possible', 'Send <code>package_id</code> (and <code>addon_ids</code>, <code>location_type_id</code>) and the list fits that appointment\'s length and travel buffers'),
                    ('Home Visit buffers', 'Each booking was padded by travel-before and return-after on its own', '<b>Chains</b>: Home Visits that follow each other within the artist\'s buffer share one trip, so the padding applies only before the first and after the last (<code>blockedRanges</code> shows the merged window)'),
                    ('Caching', 'Not set', '<code>Cache-Control: no-store</code>: never cache this call'),
                    ('Old fields', '<code>workingWindow</code>, <code>bookedRanges</code>, <code>blockedRanges</code>, buffers', 'All still present and unchanged in meaning')])
        + h4('Query parameters') + fields([
            ('artist_id', 'integer', 'required', 'Unchanged.'), ('booking_date', 'string dd-mm-yy', 'required', 'Unchanged.'),
            ('package_id', 'integer', '<b>new</b>, optional', 'The package about to be booked.'), ('addon_ids', 'string', '<b>new</b>, optional', 'Comma-separated add-on ids.'),
            ('location_type_id', 'integer', '<b>new</b>, optional', 'The booking type; a Home Visit adds travel buffers.')])
        + fields([('slotIntervalMinutes', 'integer', 'always', '30. The gap between start times.'), ('durationMinutes', 'integer', 'always', 'The length the list was built for: the package plus add-ons, or one step when no package was sent.'),
                  ('availableSlots', 'array', 'always', 'Each item <code>{startTime, endTime}</code>. Bookable right now.'), ('serverTime', 'string', 'when sent', 'The server\'s clock; use it, not the phone\'s.')], first='New response fields')
        + req_sample(av_plain) + resp_sample(av_plain, open_=True)
        + req_sample(av_home, title='Request · a day with three Home Visits in a row (14:00, 15:00, 16:00)')
        + resp_sample(av_home, title='Response · blockedRanges shows one merged window', keep=['bookedRanges', 'blockedRanges', 'bufferBeforeMinutes', 'bufferAfterMinutes', 'slotIntervalMinutes', 'durationMinutes', 'availableSlots'],
                      note='The three visits (14:00–17:00) are padded once: 13:30 before the first and 17:00 after the last, not three times.')))

    c1 = one('POST', '/customers/bookings/create/', 201)
    dup = calls('POST', '/customers/bookings/create/', 201)
    same = next((b for a, b in zip(dup, dup[1:]) if a['body']['data']['booking_id'] == b['body']['data']['booking_id']), None)
    grid = one('POST', '/customers/bookings/create/', 400, where=lambda c: 'hour or the half hour' in c['body']['message'])
    rival = one('POST', '/customers/bookings/create/', 400, where=lambda c: 'already booked' in c['body']['message'])
    out.append(card(
        'POST', '/customers/bookings/create/',
        'Request and response shapes are unchanged. Three behaviours changed: the 30-minute start grid, back-to-back Home Visit chains, and safe double taps.',
        'Customer', 'changed',
        before_now([('Start time', 'Any minute (10:07 was accepted)', 'Only on the hour or half hour. Otherwise 400 “Appointments can start only on the hour or the half hour”. A long service still starts on the grid and simply occupies several steps'),
                    ('Home Visit neighbours', 'Each visit blocked travel time on both sides of itself', 'A visit that starts within the artist\'s buffer of the previous one is chained to it (one trip), so it can be booked straight after. Chains apply to Home Visits only'),
                    ('Double tap / retry', 'Two pending bookings and two payment pages for the same slot', 'The same customer asking again for exactly the same open, unpaid booking gets <b>the same <code>booking_id</code></b> back with 201. Nothing new is created, so open one payment page, not two'),
                    ('Slot taken by someone else', 'Refused', 'Refused (unchanged): “This slot is already booked”')])
        + (req_sample(c1) + resp_sample(c1, open_=True))
        + (resp_sample(same, title='Response · the same request sent again (double tap): same booking_id, still 201') if same else '')
        + resp_sample(grid, title='Response · 400 start time off the grid') + resp_sample(rival, title='Response · 400 the slot was taken by someone else')))

    rq_bad = one('POST', '/artists/bookings/reschedule/request/', 400)
    rq_ok = one('POST', '/artists/bookings/reschedule/request/', 201)
    rs = one('PUT', '/customers/bookings/reschedule/respond/', 200)
    out.append(card(
        'POST', '/artists/bookings/reschedule/request/', 'The artist proposes a new time. The proposed start must be on the 30-minute grid, and the chain rule applies to Home Visits.',
        'Artist', 'changed',
        before_now([('Proposed start', 'Any minute', 'Only :00 or :30, otherwise 400 “Appointments can start only on the hour or the half hour”'),
                    ('Home Visit', 'Own buffers only', 'Chain rule: a proposal next to another Home Visit within the buffer joins that trip')])
        + req_sample(rq_ok) + resp_sample(rq_ok, open_=True) + resp_sample(rq_bad, title='Response · 400 off the grid (15:15)')))
    out.append(card(
        'PUT', '/customers/bookings/reschedule/respond/', 'The customer answers. Accepting never enforces the 30-minute grid.', 'Customer', 'changed',
        before_now([('Accepting a time', 'Checked like a new booking', 'A time that was already agreed before the 30-minute rule existed can still be accepted. Availability, clashes and the chain rule are still checked; only the start grid is waived')])
        + req_sample(rs) + resp_sample(rs, open_=True)))

    # ---- booking day (R6, R12)
    omw_bad = one('PUT', '/artists/bookings/on_my_way/', 400)
    omw = one('PUT', '/artists/bookings/on_my_way/', 200)
    arr = one('PUT', '/artists/bookings/arrived/', 200)
    arr_bad = one('PUT', '/artists/bookings/arrived/', 400)
    out.append(card(
        'PUT', '/artists/bookings/on_my_way/', 'In-Salon bookings have no travel steps. Home Visits and On-Site Events are unchanged. Same for <code>PUT /artists/bookings/arrived/</code>.',
        'Artist', 'changed',
        before_now([('In-Salon booking', 'Could be marked On My Way / Arrived', '400 “An In-Salon booking has no On My Way or Arrived step. Use Start Service when the customer is there”. Use <code>start_pin/request</code> instead'),
                    ('Home Visit', 'Works', 'Unchanged')])
        + req_sample(omw) + resp_sample(omw, title='Home Visit · 200 (unchanged)') + resp_sample(omw_bad, title='In-Salon · 400 refused')
        + resp_sample(arr, title='PUT /artists/bookings/arrived/ · Home Visit · 200 (unchanged)') + resp_sample(arr_bad, title='PUT /artists/bookings/arrived/ · In-Salon · 400 refused')))

    spv = one('PUT', '/artists/bookings/start_pin/verify/', 200)
    out.append(card(
        'PUT', '/artists/bookings/start_pin/verify/', 'The artist enters the PIN the customer read out. In-Salon bookings can now start this way.', 'Artist', 'changed',
        before_now([('Home Visit', 'Needs Arrived first', 'Unchanged: 400 “Artist must have arrived to start the service” without it'),
                    ('In-Salon', 'Could not start (no arrival)', 'Starts after <code>start_pin/request</code> and the customer\'s PIN. Without the request first: 400 “Request the Start Service PIN first (tap Start Service)”'),
                    ('A used PIN', 'Single use', 'Unchanged: cleared the moment it is accepted')])
        + req_sample(spv) + resp_sample(spv, open_=True)))

    cpv = one('PUT', '/artists/bookings/completion_pin/verify/', 200)
    cpr = one('PUT', '/artists/bookings/completion_pin/request/', 200)
    cpr_bad = one('PUT', '/artists/bookings/completion_pin/request/', 400)
    out.append(card(
        'PUT', '/artists/bookings/completion_pin/request/', 'Completing a service needs the photo first. Same gate on <code>PUT /artists/bookings/completion_pin/verify/</code>.', 'Artist', 'changed',
        before_now([('Completion', 'Request the PIN and verify it', 'Upload the photo first (<code>completion_proof/upload</code>), then request the PIN, then verify. Without a photo both calls return 400 “Take a photo of the finished service first, then complete it”'),
                    ('Server switch', '—', '<code>COMPLETION_PROOF_REQUIRED</code> in the server <code>.env</code> (default on). While artists are still on the old app, the backend team sets it to <code>False</code> and the photo is optional; turn it on once the new artist app is out')])
        + req_sample(cpr) + resp_sample(cpr, title='After the photo · 200') + resp_sample(cpr_bad, title='Without the photo · 400')
        + req_sample(cpv, title='Request · PUT /artists/bookings/completion_pin/verify/') + resp_sample(cpv, title='Response · completion_pin/verify · 200')))

    # ---- booking responses (R12, R13)
    done = one('GET', '/customers/bookings/get/', 200, where=lambda c: c['body']['data'].get('statusLabel', '').startswith('Completed'))
    done_view = {**done, 'body': {**done['body'], 'data': trim(done['body']['data'], ['bookingId', 'statusId', 'totalAmount', 'statusLabel', 'paymentStatus', 'completionProof', 'salonAddress'])}}
    canc = one('GET', '/customers/bookings/get/', 200, where=lambda c: c['body']['data'].get('statusLabel') == 'Cancelled')
    canc_view = {**canc, 'body': {**canc['body'], 'data': trim(canc['body']['data'], ['bookingId', 'statusId', 'statusLabel', 'paymentStatus', 'completionProof'])}}
    for method, path, role in (('GET', '/customers/bookings/get/', 'Customer'), ('GET', '/customers/bookings/get_all/', 'Customer'),
                               ('GET', '/artists/bookings/get/', 'Artist'), ('GET', '/artists/bookings/get_all/', 'Artist')):
        first = path == '/customers/bookings/get/'
        out.append(card(
            method, path, 'Every booking in the response has three new fields, in all four booking calls (customer and artist, single and list).' if first else
            f'Same three new fields on every booking returned here. See <a href="#get-customers-bookings-get">the sample on the customer single-booking call</a>.',
            role, 'changed',
            before_now([('<code>statusLabel</code>', 'The app turned <code>statusId</code> into words', 'The text to show for the status: “Pending”, “Confirmed”, “In Progress”, “Cancelled”, … and <b>“Completed and Payment Received”</b> only when the booking is completed <b>and</b> paid. A completed booking that was refunded just reads “Completed”'),
                        ('<code>paymentStatus</code>', 'Not available', '<code>paid</code> (money is held), <code>refunded</code> (paid, then fully refunded) or <code>unpaid</code>'),
                        ('<code>completionProof</code>', 'Not available', 'The finished-service photo: <code>{uploadedAt, url}</code>, or <code>null</code> until it is uploaded. <code>url</code> is an authenticated route: fetch it with the Bearer header')])
            + (req_sample(done) + resp_sample(done_view, title='Response · a completed, paid In-Salon booking', open_=True,
                                              note='Only the changed fields (and <code>salonAddress</code>, unchanged from the salon release) are shown; the rest of the booking is as before.')
               + resp_sample(canc_view, title='Response · a cancelled, refunded booking', note='<code>completionProof</code> is <code>null</code> because no photo was ever taken.') if first else '')))
    # ---- payout account notifications
    pay_calls = calls('PUT', '/artists/payout_account/set/', 200)
    pay_first, pay_same, pay_change = pay_calls[0], pay_calls[1], pay_calls[2]
    notes = calls('GET', '/notifications/get_all/', 200)

    def first_notification(call):
        item = trim(call['body']['data']['data'][0], ['notificationId', 'type', 'title', 'message', 'isRead', 'createdAt'])
        return {**call, 'body': {**call['body'], 'data': {'data': [item]}}}
    out.append(card(
        'PUT', '/artists/payout_account/set/',
        'The request and response are unchanged. What changed is which notification the artist receives, so the app no longer shows a security alert when nothing was changed.',
        'Artist', 'changed',
        before_now([('First save (end of onboarding)', '&ldquo;Payout account updated&rdquo; security notice', 'The <b>welcome</b> notification (&ldquo;Welcome to SUNNDARI!&rdquo;), once. No security notice'),
                    ('Same details saved again', 'Security notice, and verification reset to pending', 'Nothing is sent and nothing is written, so an admin\'s verification stays'),
                    ('A real change (number, IFSC, holder name or UPI)', 'Security notice', 'Security notice, once. Verification goes back to pending'),
                    ('Blank vs missing <code>upi_id</code>', '—', 'Treated as the same (no notice)')])
        + h4('Request body <small>application/json (unchanged)</small>')
        + fields([('account_holder_name', 'string', 'required', 'Name on the account.'), ('bank_account_number', 'string', 'required', '6–30 digits.'),
                  ('ifsc_code', 'string', 'required', 'IFSC code.'), ('upi_id', 'string', 'optional', 'Blank is the same as not sent.')])
        + req_sample(pay_first) + resp_sample(pay_first, open_=True, note='The response is the same for a first save, the same details again and a real change; the difference is the notification below.')
        + resp_sample(first_notification(notes[0]), title='GET /notifications/get_all/ right after the first save: the welcome (type <code>generic</code>)',
                      note='Shortened to the fields that matter. Show it as an ordinary notification; there is no email copy of the welcome.')
        + req_sample(pay_change, title='Request · a real change (new account number)')
        + resp_sample(first_notification(notes[1]), title='GET /notifications/get_all/ after the change: the security notice (type <code>payout_account_changed</code>)')
        + callout('Saving the same details again (second request above) creates no notification at all. Do not show a &ldquo;payout updated&rdquo; confirmation from the notification; rely on the 200 response.')))
    return out


# ───────────────────────── narrative sections ─────────────────────────
OVERVIEW = f"""
<section id="overview">
  <h2>What this guide covers</h2>
  <p class="section-dek">The backend work done since the salon-addresses release (commit <code>49c2547</code>), up to the payout-account notification fix: 5 new endpoints and every existing endpoint that behaves or returns something different. Everything not listed here is exactly as in the main API guide. Every request and response below was recorded from the real server code running its test suite.</p>
  <div class="tw"><table class="flow-table">
    <tr><th>New</th><th>Changed</th></tr>
    <tr><td>
      <span class="badge badge-new">new</span> Artist day view with server-made time slots<br>
      <span class="badge badge-new">new</span> In-Salon <b>Start Service</b> PIN request<br>
      <span class="badge badge-new">new</span> Completion photo: upload, and open (artist and customer)
    </td><td>
      <span class="badge badge-chg">changed</span> Sign-in calls take the device push token<br>
      <span class="badge badge-chg">changed</span> Experience ranges and Freelance + In-Studio on the profile<br>
      <span class="badge badge-chg">changed</span> Photo uploads shrunk by the server; videos processed in the background<br>
      <span class="badge badge-chg">changed</span> 30-minute slot grid, Home Visit chains, safe double taps<br>
      <span class="badge badge-chg">changed</span> In-Salon booking day, completion photo gate, status text on every booking<br>
      <span class="badge badge-chg">changed</span> Payout account: welcome on the first save, security notice only on a real change
    </td></tr>
  </table></div>
  <div class="legend">
    <span class="badge badge-new">new</span> endpoint did not exist before &nbsp;·&nbsp;
    <span class="badge badge-chg">changed</span> existing endpoint behaves or returns something different &nbsp;·&nbsp;
    <span class="badge badge-mp">multipart</span> sends files (<code>multipart/form-data</code>)
  </div>
  <div class="callout new"><b class="h">Nothing here breaks an app that is already out</b><p>No field was removed or renamed and no endpoint was taken away. Old apps keep working, with two exceptions: an artist on the old app cannot start an <b>In-Salon</b> booking (they get a clear message; ship the artist app first), and an artist on the old app cannot complete a booking while the completion photo is required (the backend team can switch that requirement off until the new artist app is out).</p></div>
</section>"""

CHECKLIST = """
<section id="checklist">
  <h2>What each app has to do</h2>
  <p class="section-dek">In priority order. Customer app first, then the artist app.</p>
  <h3>Customer app</h3>
  <ol class="check">
    <li><b>Show server-made time slots.</b> Call availability with <code>package_id</code>, <code>addon_ids</code> and <code>location_type_id</code> and show <code>availableSlots</code>; stop working out slots on the phone. Never cache the call.</li>
    <li><b>Handle a repeated create.</b> Tapping Book twice returns the same <code>booking_id</code>. Open one payment page and keep the booking id you were given.</li>
    <li><b>Show <code>statusLabel</code></b> instead of turning <code>statusId</code> into words, and <b>show the completion photo</b> when <code>completionProof</code> is not <code>null</code> (fetch <code>url</code> with the Bearer header).</li>
    <li><b>Show <code>experienceRange</code></b> (fall back to <code>yearsExperience</code> when it is <code>null</code>) and <b><code>profileTypes</code></b> on the artist page and in search.</li>
  </ol>
  <h3>Artist app</h3>
  <ol class="check">
    <li><b>Send <code>fcm_token</code> at every sign-in</b> (phone OTP, email OTP, password, Google and token refresh).</li>
    <li><b>In-Salon booking day:</b> no On My Way / Arrived. Show <b>Start Service</b> → <code>start_pin/request</code>, then a PIN entry → <code>start_pin/verify</code>. Home Visits keep On My Way → Arrived → PIN.</li>
    <li><b>Completion photo:</b> before <b>Complete service</b>, open the camera (not the gallery), upload with <code>completion_proof/upload</code>, then request and verify the completion PIN.</li>
    <li><b>Profile:</b> experience as five ranges, work type as a multi-select of Freelance / In-Studio. Photos: stop compressing, send the original (up to 25 MB).</li>
    <li><b>Portfolio video:</b> allow up to 300 MB and 90 seconds, show a “processing” state while <code>processingStatus</code> is <code>pending</code> or <code>processing</code>, and show <code>processingError</code> when it is <code>failed</code>.</li>
    <li><b>Slots:</b> use <code>GET /artists/availability/slots/</code> for the day view; reschedule proposals must start on :00 or :30.</li>
    <li><b>Payout account:</b> the security notice now appears only after a real change; the first save brings a welcome notification (type <code>generic</code>) instead. Do not treat a missing notice as a failure.</li>
  </ol>
  <h3>Backend team (server)</h3>
  <ol class="check">
    <li><b>Migrate:</b> artists 0024, 0025, 0026 and customers 0010 (<code>migrate</code> only, never <code>makemigrations</code> on the server).</li>
    <li><b>Completion photo switch:</b> set <code>COMPLETION_PROOF_REQUIRED=False</code> in <code>.env</code> until the artist app is out, then remove it.</li>
    <li><b>Video processing</b> turns on by itself once <code>ffmpeg</code> is installed on the server (and nginx <code>client_max_body_size</code> is about 320m). Until then videos behave as before.</li>
  </ol>
</section>"""

VALUES = """
<section id="values">
  <h2>Values and limits</h2>
  <p class="section-dek">The exact strings and numbers the server uses for this round.</p>
  <div class="tw"><table class="kv">
    <tr><td>experience_range</td><td><code>0-1</code> · <code>1-3</code> · <code>3-5</code> · <code>5-10</code> · <code>10+</code></td></tr>
    <tr><td>profile_types</td><td>1 or 2 of <code>freelance</code>, <code>studio</code>; no repeats</td></tr>
    <tr><td>Slot grid</td><td>Start times only at :00 and :30 (every 30 minutes). A 90-minute service occupies three steps</td></tr>
    <tr><td>Start Service window</td><td>An In-Salon booking can be started from 2 hours before its start until it is missed</td></tr>
    <tr><td>paymentStatus</td><td><code>paid</code> · <code>unpaid</code> · <code>refunded</code></td></tr>
    <tr><td>statusLabel</td><td>The status name in words (“Pending”, “Confirmed”, “In Progress”, “Cancelled”, …) or <b>Completed and Payment Received</b> (completed and paid only)</td></tr>
    <tr><td>processingStatus (portfolio)</td><td><code>pending</code> · <code>processing</code> · <code>ready</code> · <code>failed</code></td></tr>
    <tr><td>Photos in</td><td>25 MB, 60 megapixels. Out: WebP, longest side 4096 px, no metadata</td></tr>
    <tr><td>Videos in</td><td>300 MB, 90 seconds (with processing on). Out: H.264 + AAC MP4, 1080 px short side</td></tr>
    <tr><td>Completion photo</td><td>Private. Visible only to the booking's artist and customer, on an authenticated route</td></tr>
  </table></div>
</section>"""

ERRORS = """
<section id="errors">
  <h2>New refusals</h2>
  <p class="section-dek">All are HTTP 400 with <code>{"status": false, "message": "Value Error …", "error": [...]}</code>. Show the message text.</p>
  <div class="tw"><table class="flow-table"><tr><th>Where</th><th>Message</th></tr>
    <tr><td>Create booking, reschedule request</td><td>Appointments can start only on the hour or the half hour</td></tr>
    <tr><td>On my way / Arrived (In-Salon)</td><td>An In-Salon booking has no On My Way or Arrived step. Use Start Service when the customer is there</td></tr>
    <tr><td>Start PIN request (not In-Salon)</td><td>Only an In-Salon booking starts without an arrival; mark On My Way and Arrived first</td></tr>
    <tr><td>Start PIN request (not confirmed)</td><td>Booking must be confirmed to start the service</td></tr>
    <tr><td>Start PIN request (too early)</td><td>The service can only be started within 2 hours of the booking start time</td></tr>
    <tr><td>Start PIN verify (In-Salon, not requested)</td><td>Request the Start Service PIN first (tap Start Service)</td></tr>
    <tr><td>Completion photo upload</td><td>A completion photo can only be added while the service is in progress</td></tr>
    <tr><td>Completion PIN request / verify</td><td>Take a photo of the finished service first, then complete it</td></tr>
    <tr><td>Any image upload</td><td>The image is too large (60 megapixels maximum). Please choose a smaller photo</td></tr>
    <tr><td>Video upload</td><td>The video is too long (90 seconds maximum). Please trim it · This file could not be read as a video. Please choose an MP4, MOV, M4V, 3GP or WebM video · We could not process this video. Please try another file</td></tr>
    <tr><td>Profile update</td><td><code>"…" is not a valid choice.</code> for <code>experience_range</code>; “Choose each work type only once.”; “Choose freelance, studio, or both.”</td></tr>
  </table></div>
</section>"""


def build():
    new_cards, changed_cards = new_endpoints(), changed_endpoints()
    n_new, n_changed = len(new_cards), len(changed_cards)

    def toc_links(cards):
        return ''.join(f'<a href="#{re.search(r"id=\"([^\"]+)\"", c).group(1)}">{esc(re.search(r"ep-path\">([^<]+)", c).group(1).replace("&#x27;", ""))}</a>' for c in cards)

    toc = ('<a href="#overview">What this covers</a><a href="#checklist">What each app has to do</a>'
           '<div class="grp">New endpoints</div>' + toc_links(new_cards) +
           '<div class="grp">Changed endpoints</div>' + toc_links(changed_cards) +
           '<div class="grp">Reference</div><a href="#values">Values and limits</a><a href="#errors">New refusals</a>')
    body = f"""
<div class="shell">
  <aside class="toc">
    <div class="toc-brand"><span class="mark"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M4 12h10M4 17h16"/></svg></span><span>SUNNDARI API</span></div>
    <input id="q" type="search" placeholder="Search endpoints…" autocomplete="off" aria-label="Search endpoints">
    <div id="count" class="qcount"></div>
    <nav>{toc}</nav>
  </aside>
  <main class="main">
    <div class="masthead">
      <span class="eyebrow">Frontend integration guide · this round's changes</span>
      <h1>Sunndari API: what changed</h1>
      <p class="sub">Every new and changed endpoint since the salon-addresses release, each with the real request and response, and for changed ones exactly what was different before. Written for the artist app and the customer app.</p>
      <div class="meta-row">
        <div class="meta-chip"><span class="k">Base URL</span><span class="v">&#123;BASE_URL&#125;</span></div>
        <div class="meta-chip"><span class="k">Auth</span><span class="v">Bearer JWT · one session per user</span></div>
        <div class="meta-chip"><span class="k">Format</span><span class="v">JSON · multipart · camelCase out, snake_case in</span></div>
        <div class="meta-chip"><span class="k">This round</span><span class="v">{n_new} new · {n_changed} changed</span></div>
      </div>
    </div>
    {OVERVIEW}
    {CHECKLIST}
    <section id="new" class="apisec"><h2>New endpoints <span class="count">{n_new}</span></h2>{"".join(new_cards)}</section>
    <section id="changed" class="apisec"><h2>Changed endpoints <span class="count">{n_changed}</span></h2>{"".join(changed_cards)}</section>
    {VALUES}
    {ERRORS}
    <footer>Generated {date.today().isoformat()} · samples recorded from the real server by <code>tests/collect_round_examples.py</code> · regenerate with <code>python docs/tools/build_round_guide.py</code></footer>
  </main>
</div>
"""
    head = ('<title>Sunndari Changes Guide</title>\n'
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Public+Sans:ital,wght@0,400;0,500;0,600;0,700;1,400&family=JetBrains+Mono:wght@400;500;600&display=swap">\n'
            f'<style>\n{CSS}\n</style>\n')
    fragment = head + body + f'\n<script>\n{JS}\n</script>\n'
    open(os.path.join(HERE, '_round_fragment.html'), 'w', encoding='utf-8').write(fragment)
    full = ('<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">\n' + head
            + '</head><body>\n' + body + f'\n<script>\n{JS}\n</script>\n</body></html>\n')
    out = os.path.join(ROOT, 'docs', 'sundari-round-guide.html')
    open(out, 'w', encoding='utf-8').write(full)
    print(f'wrote {out} ({len(full) // 1024} KB): new={n_new} changed={n_changed}')


if __name__ == '__main__':
    build()
