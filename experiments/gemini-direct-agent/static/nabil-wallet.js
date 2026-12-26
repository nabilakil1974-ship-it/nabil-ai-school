/* NABIL wallet (browser side) — the SAME file, byte for byte, on the platform and on the teacher/board pages.
   Every request to the platform carries the activation code's session. The server answers:
     409 need_approval → only for a service that takes a big share of the balance: the share in %, nothing runs until «موافق»
     402 wallet empty / none / revoked → «اطلب كود جديد — 70114995», with a box to type the new code.
   The student sees one thing: «الباقي من رصيدك», a bar that goes down from 100 %. No money, tokens, model or cost, ever. It is refreshed
   after every service and once a minute, always inside the page's own flow: it never floats over a button, a lesson or a board.
   Config (optional, before this script): window.NABIL_WALLET = {api: 'https://nabil-openrouter-ali.onrender.com'} */
(function () {
  if (window.__nabilWallet) return; window.__nabilWallet = 1;
  var CFG = window.NABIL_WALLET || {};
  var API = (CFG.api || location.origin).replace(/\/$/, '');
  var WA = 'https://wa.me/96170114995?text=' + encodeURIComponent('مرحبا أستاذ نبيل، بدي كود جديد لمنصة NABIL AI');
  var PLATFORM = CFG.platform || (/nabil-openrouter-ali/.test(location.host) ? 'https://nabil-ai-tutor-preview.onrender.com' : '');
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
      if (previous !== m[1]) { delete localStorage.nabilLastBal; delete localStorage.nabilLastPctSession; localStorage.nabilLastAlert = '101'; }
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
  function share(x) { x = Number(x) || 0; return (x >= 10 || x === Math.round(x) ? Math.ceil(x) : x.toFixed(1)) + '%'; }
  function opId() { return (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : Date.now().toString(36) + Math.random().toString(36).slice(2); }
  function ours(url) { try { var u = new URL(url, location.href); return u.origin === location.origin || u.origin === new URL(API).origin; } catch (e) { return false; } }
  function zoomed() { return screen.width < 700 && innerWidth > 900 ? (innerWidth / screen.width * 0.92).toFixed(2) : 1; }   // a phone showing the page at desktop width: the card keeps its real size
  function box(html) {
    var g = document.createElement('div');
    g.setAttribute('style', 'position:fixed;inset:0;z-index:2147483647;background:rgba(10,30,22,.86);display:flex;align-items:center;justify-content:center;padding:16px;font-family:system-ui,sans-serif;direction:rtl');
    g.innerHTML = '<div style="background:#fff;color:#171717;border-radius:18px;max-width:420px;width:100%;padding:22px;text-align:center;box-shadow:0 10px 40px #0008">' + html + '</div>';
    g.firstChild.style.zoom = zoomed(); document.body.appendChild(g); return g;
  }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) { return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
  function note(t) {
    var n = document.createElement('div'); n.textContent = t;
    n.setAttribute('style', 'position:fixed;bottom:14px;left:50%;transform:translateX(-50%);z-index:2147483646;background:#1a7f37;color:#fff;padding:8px 14px;border-radius:999px;font:14px system-ui;direction:rtl');
    document.body.appendChild(n); setTimeout(function () { n.remove(); }, 2600);
  }
  function approve(d) {
    var q = d.quote || {};
    return new Promise(function (res) {
      var g = box('<h3 style="margin:0 0 8px">قبل ما نبلّش</h3><p style="font-size:1.1em;line-height:1.7;margin:0 0 6px">' + esc(q.text) + '</p>' +
        '<p style="color:#555;margin:0 0 14px">' + 'بينخصم حسب الشغل اللي بيصير فعلياً.</p>' +
        '<button data-a="1" style="width:100%;font:inherit;padding:12px;border:0;border-radius:10px;background:#1a7f37;color:#fff;cursor:pointer">موافق</button>' +
        '<button data-a="0" style="margin-top:8px;width:100%;font:inherit;padding:10px;border:1px solid #aaa;border-radius:10px;background:#fff;color:#171717;cursor:pointer">إلغاء</button>');
      g.addEventListener('click', function (e) {
        var a = e.target.getAttribute && e.target.getAttribute('data-a'); if (a == null) return;
        g.remove(); res(a === '1');
      });
    });
  }
  function empty(d) {
    if (document.getElementById('nabil-wallet-empty')) return;
    var g = box('<img src="/assets/nabil-robot.webp" onerror="this.remove()" alt="" style="width:96px;height:96px;object-fit:cover;border-radius:50%;border:4px solid #1a7f37">' +
      '<h3 style="margin:8px 0">' + (d.wallet === 'none' ? 'فعّل كودك' : 'خلص رصيدك') + '</h3><p style="line-height:1.7;margin:0 0 10px">' + esc(d.wallet === 'none' ? 'إذا عندك كود، اكتبو هون مرة وحدة وبيضل محفوظ على هالجهاز.' : (d.message || 'اكتب كود جديد أو تواصل مع الأستاذ نبيل على واتساب.')) + '</p>' +
      '<input placeholder="NBL-XXXX-XXXX" dir="ltr" autocomplete="off" style="width:100%;box-sizing:border-box;font:inherit;padding:12px;border:1px solid #aaa;border-radius:10px;background:#fff;color:#171717;text-align:center">' +
      '<button data-go style="width:100%;margin-top:8px;font:inherit;padding:12px;border:0;border-radius:10px;background:#1a7f37;color:#fff;cursor:pointer">' + (d.wallet === 'none' ? 'تفعيل' : 'تفعيل الكود الجديد') + '</button>' +
      '<div data-msg style="color:#cf222e;min-height:1.2em;margin-top:6px"></div>' +
      '<a href="' + WA + '" target="_blank" rel="noopener" style="display:block;padding:12px;border-radius:10px;background:#25d366;color:#fff;text-decoration:none;font-weight:700">' + (d.wallet === 'none' ? 'ما عندك كود؟ اطلبو من الأستاذ نبيل — واتساب 70114995' : 'اطلب كود جديد من الأستاذ نبيل — واتساب 70114995') + '</a>' +
      (d.wallet === 'empty' ? '' : '<button data-x style="margin-top:10px;background:none;border:0;color:#555;font:inherit;cursor:pointer">رجوع</button>'));
    g.id = 'nabil-wallet-empty';
    rawFetch(PLATFORM + '/api/whish/checkout').then(function (r) { return r.json(); }).then(function (x) {   // only when paying on the platform is switched on
      if (!x.open) return;
      var p = document.createElement('a'); p.href = PLATFORM + '/pay.html'; p.textContent = 'اشترك عبر Whish Money';
      p.setAttribute('style', 'display:block;margin-bottom:8px;padding:12px;border-radius:10px;background:#155eef;color:#fff;text-decoration:none;font-weight:700');
      var w = g.querySelector('a[href^="https://wa.me"]'); w.parentNode.insertBefore(p, w);
    }).catch(function () {});
    var back = g.querySelector('[data-x]'); if (back) back.onclick = function () { g.remove(); };
    g.querySelector('[data-go]').onclick = function () {
      var b = this, m = g.querySelector('[data-msg]'); b.disabled = true; m.textContent = '';
      rawFetch(API + '/api/student/code/activate', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code: g.querySelector('input').value})})
        .then(function (r) { return r.json().then(function (x) { if (!r.ok) throw new Error(typeof x.detail === 'string' ? x.detail : 'صار خطأ'); return x; }); })
        .then(function (x) { balanceRequestId++; ls(KEY, x.session); ls('nabilGateOk', String(Date.now())); ls('nabilLastBal', null); ls('nabilLastPctSession', x.session); ls('nabilLastAlert', '101'); g.remove(); note('تفعّل الكود ✓ اكبس الزر من جديد.'); refresh(); })
        .catch(function (e) { m.textContent = e.message === 'Failed to fetch' ? 'ما في اتصال، جرّب كمان شوي.' : e.message; })
        .then(function () { b.disabled = false; });
    };
  }
  // «الباقي من رصيدك»: a bar with its percentage. Where the page has a header it sits inside it; a page that scrolls gets a slim strip
  // on top; a full-screen lesson board (nothing scrolls) only gets a 4 px line on its upper edge that lets every tap through.
  var badge = null;
  var inFrame = (function () { try { return window.top !== window; } catch (e) { return true; } })();
  var CSS = '#nabil-balance{display:inline-grid;grid-template-columns:auto auto;align-items:center;gap:1px 8px;flex:0 0 auto;box-sizing:border-box;margin:0;padding:4px 10px;border:1px solid #398c78;border-radius:12px;background:#102f39;color:#f4fff9;font:600 11px/1.25 system-ui,Tahoma,sans-serif;direction:rtl;white-space:nowrap}' +
    '#nabil-balance .nbl{grid-column:1}#nabil-balance b{grid-column:2;grid-row:1/3;font-size:15px;color:#8df0bd;direction:ltr;unicode-bidi:isolate}#nabil-balance .nbt{grid-column:1;display:block;width:100%;height:6px;border-radius:9px;overflow:hidden;background:#284653}' +
    '#nabil-balance .nbf{display:block;height:100%;border-radius:9px;background:#3fd18f;transition:width .4s}#nabil-balance.mid{border-color:#bf8700}#nabil-balance.mid .nbf{background:#e8b84b}#nabil-balance.low{border-color:#ef6262}#nabil-balance.low .nbf{background:#ef6262}' +
    '#nabil-balance.strip{display:grid;width:max-content;max-width:100%;margin:6px auto}' +
    '#nabil-balance.line{position:fixed;display:block;top:0;left:0;right:0;width:100%;height:4px;padding:0;border:0;border-radius:0;background:transparent;pointer-events:none;z-index:2147483000}#nabil-balance.line>span:not(.nbt),#nabil-balance.line>b{display:none}#nabil-balance.line .nbt{width:100%;height:4px;border-radius:0;background:transparent}' +
    '#nabil-balance.big{font-size:17px;padding:8px 16px;gap:3px 12px}#nabil-balance.big b{font-size:25px}#nabil-balance.big .nbt{height:9px}@media(max-width:700px){#nabil-balance{padding:3px 8px;gap:1px 6px;font-size:10px}#nabil-balance b{font-size:13px}#nabil-balance .nbt{height:5px}}@media print{#nabil-balance{display:none!important}}';
  function place() {                              // the element to sit in, and how
    var slot = document.querySelector('[data-balance]'); if (slot) return {at: slot, cls: 'inhead'};
    var head = document.querySelector('#app > header') || document.querySelector('body > header, main > header, header');
    if (head && head.offsetParent !== null) return {at: head, cls: 'inhead'};
    if (head) return {at: head, cls: 'inhead'};   // hidden for a moment (board on a sideways phone): it comes back with the header
    var fixed = /hidden|clip/.test(getComputedStyle(document.body).overflowY) || /hidden/.test(getComputedStyle(document.documentElement).overflowY);
    return {at: document.body, cls: fixed ? 'line' : 'strip', first: !fixed};
  }
  function showBadge(d, session) {                // d: {percent_left}
    if (session && ls(KEY) !== session) return;
    if (!document.body || inFrame || !d || typeof d.percent_left !== 'number') return;   // inside the live-Nabil panel: the page around it shows the balance
    if (!badge) {
      var css = document.createElement('style'); css.textContent = CSS; document.head.appendChild(css);
      badge = document.createElement('div'); badge.id = 'nabil-balance'; badge.setAttribute('role', 'status');
      badge.innerHTML = '<span class="nbl">الباقي من رصيدك</span><b></b><span class="nbt"><i class="nbf"></i></span>';
    }
    var p = place(), pct = Math.max(0, Math.min(100, Number(d.percent_left) || 0));
    if (badge.parentNode !== p.at) p.first ? p.at.insertBefore(badge, p.at.firstChild) : p.at.appendChild(badge);
    var big = p.cls !== 'line' && screen.width < 700 && innerWidth > 900 ? ' big' : '';      // a phone showing the page at desktop width: everything is shrunk, the balance must stay readable
    badge.className = p.cls + big + (pct <= 10 ? ' low' : pct <= 30 ? ' mid' : '');
    var usd = typeof d.left_usd === 'number' ? d.left_usd : null;      // 25/12: dollars, what is left of what he paid
    var shown = usd !== null ? '$' + usd.toFixed(2) : share(pct);
    badge.querySelector('b').textContent = shown;
    badge.querySelector('.nbf').style.width = pct + '%';
    badge.setAttribute('aria-label', 'الباقي من رصيدك ' + shown); badge.title = 'الباقي من رصيدك';
    var last = +(ls('nabilLastAlert') || 101), st = [30, 10];
    for (var i = st.length - 1; i >= 0; i--) if (last > st[i] && pct <= st[i] && pct > 0) { note('الباقي من رصيدك ' + shown); break; }
    ls('nabilLastBal', JSON.stringify(usd !== null ? {percent_left: pct, left_usd: usd} : {percent_left: pct})); ls('nabilLastPctSession', session || ls(KEY) || ''); ls('nabilLastAlert', String(pct));
  }
  function lastKnown() { try { return ls('nabilLastPctSession') === ls(KEY) ? JSON.parse(ls('nabilLastBal')) : null; } catch (e) { return null; } }
  // The balance reached 0: the platform stops here, at once, with the same «اكتب كودك / اطلب كود جديد» card, on any page.
  function expired(msg) {
    if (document.getElementById('nabil-wallet-empty')) return;
    ls('nabilGateOk', null);
    try { window.speechSynthesis.cancel(); document.querySelectorAll('audio,video').forEach(function (m) { m.pause(); }); } catch (e) {}
    showBadge({percent_left: 0, left_usd: 0});
    empty({wallet: 'empty', message: msg || 'خلص رصيدك. اكتب كود جديد أو تواصل مع الأستاذ نبيل على واتساب.'});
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
        showBadge(d, s);
      }).catch(function () {});
  }
  function start() {
    var old = ls(KEY) && lastKnown(); if (old) showBadge(old, ls(KEY));     // at once, from the last known balance of this exact code; then fresh
    refresh();
    setInterval(function () { if (!document.hidden) refresh(); }, 60000);
    document.addEventListener('visibilitychange', function () { if (!document.hidden) refresh(); });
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
        if (resp.status === 402 && d.wallet) { if (d.wallet === 'empty' || d.wallet === 'exhausted') expired(d.message); else if (d.wallet === 'insufficient') note(d.message); else empty(d); return resp; }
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
    ls('nabilLastBal', null); ls('nabilLastPctSession', null); ls('nabilLastAlert', '101');
    if (badge) { badge.remove(); badge = null; }
    refresh();
  });
  window.NabilWallet = {balance: function () { var s = ls(KEY) || ''; return rawFetch(API + '/api/wallet/balance', {headers: {'x-nabil-code-session': s}, cache: 'no-store'}).then(function (r) { return r.json(); }); }, empty: empty, expired: expired, refresh: refreshSoon};
})();
