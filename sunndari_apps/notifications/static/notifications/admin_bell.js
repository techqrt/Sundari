/* Bell for the Django admin: artists who finished onboarding and wait for approval.
   Polls /admin/notifications/bell/ every 30 s and when the tab is shown again; the rows live in the database, so a refresh or a
   closed browser loses nothing. Texts are set with textContent (artist names are user input). */
(function () {
  var URL = '/admin/notifications/bell/';
  var URL_ = window.URL;
  var EVERY_MS = 30000;
  var known = null;           // unread count seen last, null until the first answer
  var items = [];
  var button, badge, panel, toast;
  var baseTitle = document.title;
  // Desktop alerts (the browser's own notification, shown even when this tab is in the background) need the admin's permission,
  // which a browser only lets a click ask for: see the button in the list. They work while the admin page stays open.
  var CAN_ALERT = 'Notification' in window;

  function el(tag, css, text) {
    var node = document.createElement(tag);
    if (css) node.style.cssText = css;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function csrf() {
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }
  function when(iso) {
    var d = new Date(iso);
    return isNaN(d) ? '' : d.toLocaleString();
  }

  function build() {
    button = el('button', 'position:fixed;top:12px;right:16px;z-index:9999;width:40px;height:40px;border-radius:50%;border:1px solid #d1d5db;background:#fff;cursor:pointer;font-size:18px;line-height:1;box-shadow:0 1px 4px rgba(0,0,0,.15)', '\uD83D\uDD14');
    button.type = 'button';
    button.setAttribute('aria-label', 'Artists waiting for approval');
    badge = el('span', 'position:absolute;top:-4px;right:-4px;min-width:18px;height:18px;padding:0 4px;border-radius:9px;background:#dc2626;color:#fff;font-size:11px;line-height:18px;text-align:center;display:none');
    button.appendChild(badge);
    panel = el('div', 'position:fixed;top:58px;right:16px;z-index:9999;width:360px;max-width:calc(100vw - 32px);max-height:70vh;overflow:auto;background:#fff;color:#111827;border:1px solid #d1d5db;border-radius:8px;box-shadow:0 6px 24px rgba(0,0,0,.2);display:none');
    toast = el('div', 'position:fixed;top:58px;right:16px;z-index:10000;max-width:340px;background:#111827;color:#fff;padding:10px 14px;border-radius:8px;box-shadow:0 6px 24px rgba(0,0,0,.3);display:none;cursor:pointer;font-size:13px');
    button.addEventListener('click', function () {
      panel.style.display = panel.style.display === 'none' ? 'block' : 'none';
      toast.style.display = 'none';
    });
    toast.addEventListener('click', function () { toast.style.display = 'none'; panel.style.display = 'block'; });
    document.body.appendChild(button);
    document.body.appendChild(panel);
    document.body.appendChild(toast);
  }

  function markRead(artistId) {
    var body = new URLSearchParams();
    if (artistId) body.set('artist_id', artistId);
    return fetch(URL + 'read/', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf(), 'Content-Type': 'application/x-www-form-urlencoded' },
      body: body.toString()
    }).then(poll);
  }

  function render() {
    var unread = items.filter(function (i) { return !i.isRead; }).length;
    badge.textContent = unread > 99 ? '99+' : String(unread);
    badge.style.display = unread ? 'block' : 'none';
    panel.textContent = '';
    document.title = unread ? '(' + unread + ') ' + baseTitle : baseTitle;
    var head = el('div', 'display:flex;justify-content:space-between;align-items:center;padding:10px 14px;border-bottom:1px solid #e5e7eb;font-weight:600', 'Artists waiting for approval');
    if (unread) {
      var all = el('button', 'border:0;background:none;color:#2563eb;cursor:pointer;font-size:12px', 'Mark all read');
      all.type = 'button';
      all.addEventListener('click', function () { markRead(null); });
      head.appendChild(all);
    }
    panel.appendChild(head);
    if (CAN_ALERT && Notification.permission === 'default') {
      var ask = el('button', 'display:block;width:100%;padding:8px 14px;border:0;border-bottom:1px solid #e5e7eb;background:#fffbeb;color:#92400e;cursor:pointer;font-size:12px;text-align:left', 'Turn on desktop alerts for new artists');
      ask.type = 'button';
      ask.addEventListener('click', function () {
        try { Promise.resolve(Notification.requestPermission()).then(render); } catch (e) { render(); }
      });
      panel.appendChild(ask);
    } else if (CAN_ALERT && Notification.permission === 'granted') {
      var test = el('button', 'display:block;width:100%;padding:6px 14px;border:0;border-bottom:1px solid #e5e7eb;background:#f0fdf4;color:#166534;cursor:pointer;font-size:12px;text-align:left', 'Desktop alerts are on. Send a test alert');
      test.type = 'button';
      test.addEventListener('click', function () {
        wake();
        chime();
        desktopAlert({ artistId: 'test', message: 'This is a test alert. New artists will appear like this.' }, true);
      });
      panel.appendChild(test);
    } else if (CAN_ALERT && Notification.permission === 'denied') {
      panel.appendChild(el('div', 'padding:8px 14px;border-bottom:1px solid #e5e7eb;background:#f9fafb;color:#6b7280;font-size:12px', 'Desktop alerts are blocked for this site. Allow notifications in the browser\u2019s site settings to get them.'));
    }
    if (!soundReady()) {
      panel.appendChild(el('div', 'padding:6px 14px;border-bottom:1px solid #e5e7eb;background:#f9fafb;color:#6b7280;font-size:12px', 'Sound is off until you click anywhere on this page once.'));
    }
    if (!items.length) panel.appendChild(el('div', 'padding:16px 14px;color:#6b7280;font-size:13px', 'No notifications yet.'));
    items.forEach(function (item) {
      var row = el('a', 'display:block;padding:10px 14px;border-bottom:1px solid #f3f4f6;text-decoration:none;color:inherit;background:' + (item.isRead ? '#fff' : '#eff6ff'));
      row.href = item.url;
      row.appendChild(el('div', 'font-size:13px;font-weight:' + (item.isRead ? '400' : '600'), item.artistName + ' (Artist ID: ' + item.artistId + ')'));
      row.appendChild(el('div', 'font-size:12px;color:#4b5563;margin-top:2px', item.message));
      row.appendChild(el('div', 'font-size:11px;color:#9ca3af;margin-top:2px', when(item.createdAt) + (item.isRead ? '' : ' \u00B7 new')));
      row.addEventListener('click', function () { if (!item.isRead) markRead(item.artistId); });
      panel.appendChild(row);
    });
  }

  // The chime is made in the page (no audio file). A browser keeps a page silent until the admin has clicked or pressed a key on it
  // once, so the first such action wakes the audio; until then the list says so.
  var audio = null;
  function wake() {
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      audio = audio || new Ctx();
      if (audio.state === 'suspended') audio.resume();
    } catch (e) { /* no audio here: the alert still shows */ }
  }
  function soundReady() { return !!audio && audio.state === 'running'; }
  function chime() {
    if (!soundReady()) return;
    try {
      [[880, 0], [1175, 0.18]].forEach(function (note) {
        var osc = audio.createOscillator(), gain = audio.createGain(), start = audio.currentTime + note[1];
        osc.type = 'sine';
        osc.frequency.value = note[0];
        gain.gain.setValueAtTime(0.0001, start);
        gain.gain.exponentialRampToValueAtTime(0.25, start + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.45);
        osc.connect(gain);
        gain.connect(audio.destination);
        osc.start(start);
        osc.stop(start + 0.5);
      });
    } catch (e) { /* ignore */ }
  }

  function desktopAlert(item, isTest) {
    if (!CAN_ALERT || Notification.permission !== 'granted') return;
    try {
      var alert = new Notification('New artist waiting for approval', {
        body: item ? item.message : 'An artist finished onboarding.',
        tag: 'artist-onboarding-' + (item ? item.artistId : 'new') + (isTest ? '-' + Date.now() : '')   // the same artist never alerts twice
      });
      alert.onerror = function () { window.console && console.warn('The browser refused the desktop alert'); };
      alert.onclick = function () {
        window.focus();
        panel.style.display = 'block';
        toast.style.display = 'none';
        alert.close();
      };
    } catch (e) {
      /* some browsers refuse a page-made notification: the toast still shows */
      window.console && console.warn('Desktop alert failed:', e);
    }
  }

  function poll() {
    return fetch(URL, { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (data) {
        items = data.items || [];
        render();
        if (known !== null && data.unread > known) {
          var newest = items.filter(function (i) { return !i.isRead; })[0];
          toast.textContent = newest ? newest.message : 'New artist waiting for approval.';
          toast.style.display = 'block';
          setTimeout(function () { toast.style.display = 'none'; }, 12000);
          chime();
          desktopAlert(newest);
        }
        known = data.unread;
      })
      .catch(function () { /* signed out or offline: the next tick tries again */ });
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (!document.querySelector('form[action*="logout"], [href*="logout"]')) return;   // not on the login page
    build();
    ['click', 'keydown', 'touchstart'].forEach(function (name) {
      document.addEventListener(name, function () { var was = soundReady(); wake(); if (!was) setTimeout(render, 100); }, { passive: true });
    });
    poll();
    var ticking = false;
    try {
      var blob = new Blob(['setInterval(function(){postMessage(1)},' + EVERY_MS + ')'], { type: 'text/javascript' });
      var ticker = new Worker(URL_.createObjectURL(blob));
      ticker.onmessage = poll;
      ticking = true;
    } catch (e) { /* no workers: fall back to the page's own timer */ }
    if (!ticking) setInterval(poll, EVERY_MS);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) poll(); });
  });
})();
