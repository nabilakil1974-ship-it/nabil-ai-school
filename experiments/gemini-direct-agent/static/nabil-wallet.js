/* NABIL wallet (browser side) — the same file on the platform and on the teacher/board pages.
   Every request to the platform carries the activation code's session. The server answers:
     409 need_approval → the price is shown; nothing runs until «موافق» (then the SAME operation is sent again)
     402 wallet empty / none / revoked → «اطلب كود جديد — 70114995», with a box to type the new code.
   A short-price service (question, voice) asks once a day per service, then shows its price in a small note each time.
   Config (optional, before this script): window.NABIL_WALLET = {api: 'https://nabil-openrouter-ali.onrender.com'} */
(function () {
  if (window.__nabilWallet) return; window.__nabilWallet = 1;
  var CFG = window.NABIL_WALLET || {};
  var API = (CFG.api || location.origin).replace(/\/$/, '');
  var WA = 'https://wa.me/96170114995?text=' + encodeURIComponent('مرحبا أستاذ نبيل، بدي كود جديد لمنصة NABIL AI');
  var KEY = 'nabilCodeSession';
  var balanceRequestId = 0;
  var rawFetch = window.fetch.bind(window);
  var SITES = ['nabil-ai-tutor-preview.onrender.com', 'nabil-openrouter-ali.onrender.com'].concat(CFG.sites || []);
  try { SITES.push(new URL(API).host); } catch (e) {}
  (function takeFromLink() {                    // arrived from the other NABIL site with the code: keep it here, clean the address
    var m = /[#&]nabil_cs=([\w-]{20,200})/.exec(location.hash);
    if (!m) return;
    try {
      var previous = localStorage.nabilCodeSession;
      localStorage.nabilCodeSession = m[1]; localStorage.nabilGateOk = String(Date.now());
      if (previous !== m[1]) { delete localStorage.nabilLastPct; delete localStorage.nabilLastPctSession; localStorage.nabilLastAlert = '101'; }
    } catch (e) {}
    var h = location.hash.replace(/[#&]?nabil_cs=[\w-]+/, '').replace(/^#&/, '#');
    try { history.replaceState(null, '', location.pathname + location.search + (h === '#' ? '' : h)); } catch (e) {}
  })();
  document.addEventListener('click', function (e) {   // going to the other NABIL site: the code goes along, no second activation
    var a = e.target.closest && e.target.closest('a[href]'); if (!a) return;
    var s = null; try { s = localStorage.nabilCodeSession; } catch (x) {}
    if (!s) return;
    try { var u = new URL(a.href, location.href); if (u.host === location.host || SITES.indexOf(u.host) < 0) return;
      u.hash = (u.hash && u.hash !== '#' ? u.hash + '&' : '#') + 'nabil_cs=' + s; a.href = u.toString(); } catch (x) {}
  }, true);
  function ls(k, v) { try { if (v === undefined) return localStorage[k]; if (v === null) delete localStorage[k]; else localStorage[k] = v; } catch (e) { return undefined; } }
  function opId() { return (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2); }
  function today() { return new Date().toISOString().slice(0, 10); }
  function ours(url) { try { var u = new URL(url, location.href); return u.origin === location.origin || u.origin === new URL(API).origin; } catch (e) { return false; } }
  function box(html) {
    var g = document.createElement('div');
    g.setAttribute('style', 'position:fixed;inset:0;z-index:2147483647;background:rgba(10,30,22,.86);display:flex;align-items:center;justify-content:center;padding:16px;font-family:system-ui,sans-serif;direction:rtl');
    g.innerHTML = '<div style="background:#fff;color:#171717;border-radius:18px;max-width:420px;width:100%;padding:22px;text-align:center;box-shadow:0 10px 40px #0008">' + html + '</div>';
    document.body.appendChild(g); return g;
  }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
  function note(t) {
    var n = document.createElement('div'); n.textContent = t;
    n.setAttribute('style', 'position:fixed;bottom:14px;left:50%;transform:translateX(-50%);z-index:2147483646;background:#1a7f37;color:#fff;padding:8px 14px;border-radius:999px;font:14px system-ui;direction:rtl');
    document.body.appendChild(n); setTimeout(function () { n.remove(); }, 2600);
  }
  function approve(d) {
    var q = d.quote || {};
    var auto = q.kind === 'metered' && ls('nabilOk_' + q.service) === today();
    if (auto) { note(q.text || ''); return Promise.resolve(true); }
    return new Promise(function (res) {
      var g = box('<h3 style="margin:0 0 8px">قبل ما نبلّش</h3><p style="font-size:1.1em;line-height:1.7;margin:0 0 6px">' + esc(q.text) + '</p>' +
        '<p style="color:#555;margin:0 0 14px">باقي برصيدك: ' + esc(d.percent_left) + '%. بينخصم بس إذا نجحت الخدمة.</p>' +
        '<button data-a="1" style="width:100%;font:inherit;padding:12px;border:0;border-radius:10px;background:#1a7f37;color:#fff;cursor:pointer">موافق</button>' +
        '<button data-a="0" style="margin-top:8px;width:100%;font:inherit;padding:10px;border:1px solid #aaa;border-radius:10px;background:#fff;cursor:pointer">إلغاء</button>');
      g.addEventListener('click', function (e) {
        var a = e.target.getAttribute && e.target.getAttribute('data-a'); if (a == null) return;
        g.remove(); if (a === '1' && q.kind === 'metered') ls('nabilOk_' + q.service, today()); res(a === '1');
      });
    });
  }
  function empty(d) {
    if (document.getElementById('nabil-wallet-empty')) return;
    var g = box('<img src="/assets/nabil-robot.webp" onerror="this.remove()" alt="" style="width:96px;height:96px;object-fit:cover;border-radius:50%;border:4px solid #1a7f37">' +
      '<h3 style="margin:8px 0">' + (d.wallet === 'none' ? 'فعّل كودك' : 'اطلب كود جديد — 70114995') + '</h3><p style="line-height:1.7;margin:0 0 10px">' + esc(d.wallet === 'none' ? 'إذا عندك كود، اكتبو هون مرة وحدة وبيضل محفوظ على هالجهاز.' : (d.message || 'خلص رصيدك.')) + '</p>' +
      '<input placeholder="NBL-XXXX-XXXX" dir="ltr" autocomplete="off" style="width:100%;box-sizing:border-box;font:inherit;padding:12px;border:1px solid #aaa;border-radius:10px;text-align:center">' +
      '<button data-go style="width:100%;margin-top:8px;font:inherit;padding:12px;border:0;border-radius:10px;background:#1a7f37;color:#fff;cursor:pointer">' + (d.wallet === 'none' ? 'تفعيل' : 'تفعيل الكود الجديد') + '</button>' +
      '<div data-msg style="color:#cf222e;min-height:1.2em;margin-top:6px"></div>' +
      '<a href="' + WA + '" target="_blank" rel="noopener" style="display:block;padding:12px;border-radius:10px;background:#25d366;color:#fff;text-decoration:none;font-weight:700">' + (d.wallet === 'none' ? 'ما عندك كود؟ اطلبو من الأستاذ نبيل — واتساب 70114995' : 'اطلب كود جديد من الأستاذ نبيل — واتساب 70114995') + '</a>' +
      (d.wallet === 'empty' ? '' : '<button data-x style="margin-top:10px;background:none;border:0;color:#555;font:inherit;cursor:pointer">رجوع</button>'));
    g.id = 'nabil-wallet-empty';
    var back = g.querySelector('[data-x]'); if (back) back.onclick = function () { g.remove(); };
    g.querySelector('[data-go]').onclick = function () {
      var b = this, m = g.querySelector('[data-msg]'); b.disabled = true; m.textContent = '';
      rawFetch(API + '/api/student/code/activate', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code: g.querySelector('input').value})})
        .then(function (r) { return r.json().then(function (x) { if (!r.ok) throw new Error(typeof x.detail === 'string' ? x.detail : 'صار خطأ'); return x; }); })
        .then(function (x) { balanceRequestId++; ls(KEY, x.session); ls('nabilGateOk', String(Date.now())); ls('nabilLastPct', null); ls('nabilLastPctSession', x.session); ls('nabilLastAlert', '101'); g.remove(); note('تفعّل الكود ✓ اكبس الزر من جديد.'); refresh(); })
        .catch(function (e) { m.textContent = e.message === 'Failed to fetch' ? 'ما في اتصال، جرّب كمان شوي.' : e.message; })
        .then(function () { b.disabled = false; });
    };
  }
  // The student's balance, always as a %: a small badge that goes down as he uses the platform; tap it for the price list.
  var badge = null, timer = null;
  var inFrame = (function () { try { return window.top !== window; } catch (e) { return true; } })();
  function showBadge(p, session) {
    if (session && ls(KEY) !== session) return;
    if (!document.body || inFrame) return;            // inside the live-Nabil panel: the page around it shows the balance
    if (!badge) {
      badge = document.createElement('button'); badge.type = 'button'; badge.id = 'nabil-balance';
      badge.setAttribute('style', 'position:fixed;top:10px;left:10px;z-index:2147483645;border:0;border-radius:999px;padding:6px 12px;font:600 14px system-ui;background:#1a7f37;color:#fff;box-shadow:0 2px 8px #0004;cursor:pointer;direction:rtl');
      badge.onclick = priceList; document.body.appendChild(badge);
    }
    var fs = document.fullscreenElement || document.webkitFullscreenElement;   // a board in full screen: the badge goes in with it
    var home = fs && fs !== document.documentElement ? fs : document.body;
    if (badge.parentNode !== home) home.appendChild(badge);
    badge.textContent = '🔋 رصيدك ' + p + '% · الأسعار';
    badge.style.background = p <= 10 ? '#cf222e' : p <= 30 ? '#bf8700' : '#1a7f37';
    var last = +(ls('nabilLastAlert') || 101), st = [80, 50, 30, 10];
    for (var i = 0; i < st.length; i++) if (last > st[i] && p <= st[i]) { note('باقي برصيدك ' + p + '%'); break; }
    ls('nabilLastPct', String(p)); ls('nabilLastPctSession', session || ls(KEY) || ''); ls('nabilLastAlert', String(p));
  }
  // The balance reached 0: the platform stops here, at once, with the same «اكتب كودك / اطلب كود جديد» card, on any page.
  function expired(msg) {
    if (document.getElementById('nabil-wallet-empty')) return;
    ls('nabilLastPct', '0'); ls('nabilGateOk', null);
    try { window.speechSynthesis.cancel(); document.querySelectorAll('audio,video').forEach(function (m) { m.pause(); }); } catch (e) {}
    showBadge(0);
    empty({wallet: 'empty', message: msg || 'خلص رصيدك. اكتب كود جديد أو اطلبو من الأستاذ نبيل.'});
    tell('wallet-empty');
  }
  // Inside the live-Nabil panel: the page around it shows the balance and the card too.
  function tell(what) { if (inFrame) try { window.parent.postMessage({nabil: what}, '*'); } catch (e) {} }
  // After every service that may have cost something, the fresh balance (not a minute later).
  var soon = null;
  function refreshSoon() { clearTimeout(soon); soon = setTimeout(function () { refresh(); tell('wallet-changed'); }, 250); }
  function spends(url, method) {
    var p = new URL(url, location.href).pathname;
    if (/\/api\/(wallet|student\/code)\/(?!ask|open)|\/api\/voice\/screen/.test(p)) return false;
    return method !== 'GET' || /^\/api\/(tts|lesson-cache|batches\/)|-word\.json$/.test(p);
  }
  function watch(resp) {                          // when the answer has fully arrived the server has already settled it
    try {
      var c = resp.clone(); if (!c.body) return refreshSoon();
      var r = c.body.getReader(); (function next() { r.read().then(function (x) { if (x.done) refreshSoon(); else next(); }, refreshSoon); })();
    } catch (e) { refreshSoon(); }
  }
  function refresh() {
    var s = ls(KEY); if (!s) return;
    var requestId = ++balanceRequestId;
    rawFetch(API + '/api/wallet/balance', {headers: {'x-nabil-code-session': s}, cache: 'no-store'}).then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        // Never paint a delayed balance from an older request or a replaced activation code.
        if (requestId !== balanceRequestId || ls(KEY) !== s || !d) return;
        if (d.status === 'exhausted' || d.percent_left === 0) return expired();
        if (typeof d.percent_left === 'number') showBadge(d.percent_left, s);
      }).catch(function () {});
  }
  function priceList() {
    var s = ls(KEY) || '';
    rawFetch(API + '/api/wallet/my-prices', {headers: {'x-nabil-code-session': s}, cache: 'no-store'}).then(function (r) { return r.json(); }).then(function (d) {
      if (ls(KEY) !== s) return;
      var g = box('<h3 style="margin:0 0 6px">لائحة الأسعار</h3><p style="margin:0 0 10px;color:#555">باقي برصيدك: ' + esc(d.percent_left) + '%. كل خدمة بتنخصم كنسبة من اشتراكك:</p>' +
        '<table style="width:100%;border-collapse:collapse;text-align:right">' + (d.fixed || []).map(function (x) {
          return '<tr><td style="padding:6px;border-bottom:1px solid #eee">' + esc(x.label) + '</td><td style="padding:6px;border-bottom:1px solid #eee;white-space:nowrap">' + esc(x.percent) + '</td></tr>'; }).join('') + '</table>' +
        '<p style="margin:10px 0;line-height:1.6;color:#555">' + esc(d.metered || '') + '</p>' +
        '<button data-x style="width:100%;font:inherit;padding:10px;border:0;border-radius:10px;background:#1a7f37;color:#fff;cursor:pointer">تمام</button>');
      g.querySelector('[data-x]').onclick = function () { g.remove(); };
    }).catch(function () {});
  }
  function start() {
    if (ls(KEY) && ls('nabilLastPct') && ls('nabilLastPctSession') === ls(KEY)) showBadge(+ls('nabilLastPct'), ls(KEY)); // cached value belongs to this exact session
    refresh();
    setInterval(function () { if (!document.hidden) refresh(); }, 30000);   // Nabil talking in a panel spends too
    ['fullscreenchange', 'webkitfullscreenchange'].forEach(function (ev) { document.addEventListener(ev, function () { if (badge && ls('nabilLastPctSession') === ls(KEY)) showBadge(+(ls('nabilLastPct') || 100), ls(KEY)); }); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
  function detailOf(resp) {
    return resp.clone().json().then(function (j) { var d = j && (j.detail || j.wallet_detail); return d && typeof d === 'object' ? d : null; }).catch(function () { return null; });
  }
  window.fetch = function (input, init) {
    var url = typeof input === 'string' ? input : (input && input.url) || String(input);
    if (!ours(url)) return rawFetch(input, init);
    init = Object.assign({}, init || {});
    var keep = (typeof input !== 'string' && input && input.clone) ? input.clone() : null;
    var h = new Headers(init.headers || (keep ? keep.headers : undefined));
    var s = ls(KEY); if (s && !h.has('x-nabil-code-session')) h.set('x-nabil-code-session', s);
    if (!h.has('x-nabil-op')) h.set('x-nabil-op', opId());
    init.headers = h;
    function send(again) { return rawFetch(again && keep ? keep.clone() : input, init); }
    return send(false).then(function (resp) {
      if (ls(KEY) !== s) return resp;
      if (resp.status !== 409 && resp.status !== 402) { if (s && spends(url, String(init.method || (keep && keep.method) || 'GET').toUpperCase())) watch(resp); return resp; }
      return detailOf(resp).then(function (d) {
        if (ls(KEY) !== s || !d) return resp;
        if (resp.status === 402 && d.wallet) { if (d.wallet === 'empty') expired(d.message); else if (d.wallet === 'insufficient') note(d.message); else empty(d); return resp; }
        if (resp.status === 409 && d.need_approval) {
          return approve(d).then(function (yes) {
            if (!yes || ls(KEY) !== s) return resp;
            h.set('x-nabil-approve', '1'); if (d.op) h.set('x-nabil-op', d.op);
            return send(true).then(function (r2) {
                            if (r2.status === 402) detailOf(r2).then(function (d2) { if (d2 && d2.wallet) (d2.wallet === 'empty' ? expired(d2.message) : empty(d2)); });
              if (r2.ok) watch(r2);
              return r2;
            });
          });
        }
        return resp;
      });
    });
  };
  window.addEventListener('storage', function (e) {
    if (e.key !== KEY) return;
    balanceRequestId++;
    ls('nabilLastPct', null); ls('nabilLastPctSession', null); ls('nabilLastAlert', '101');
    if (badge) { badge.remove(); badge = null; }
    refresh();
  });
  window.NabilWallet = {balance: function () { var s = ls(KEY) || ''; return rawFetch(API + '/api/wallet/balance', {headers: {'x-nabil-code-session': s}, cache: 'no-store'}).then(function (r) { return r.json(); }); }, empty: empty, expired: expired, refresh: refreshSoon};
})();
