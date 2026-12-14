"""The long board as in class: the drawing pinned in the lower part, the board following the writing, and the long
pointer of the old «Lines and circles» lab going from Nabil to each point he names (answer streamed like Gemini's)."""
import subprocess, sys, time
web = subprocess.Popen([sys.executable, "-m", "http.server", "5063"], cwd="/home/claude/nabil-digital-executive-agent/public", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1.5)
import json
from playwright.sync_api import sync_playwright
SVG = ('<svg viewBox="0 0 400 220" xmlns="http://www.w3.org/2000/svg"><circle cx="120" cy="110" r="60" fill="none" stroke="white" stroke-width="2"/>'
       '<line x1="120" y1="110" x2="330" y2="110" stroke="white" stroke-dasharray="5 4"/><circle cx="225" cy="110" r="105" fill="none" stroke="#ffd966" stroke-dasharray="5 4"/>'
       '<line x1="330" y1="110" x2="137" y2="52" stroke="white" stroke-width="2"/><line x1="330" y1="110" x2="137" y2="168" stroke="white" stroke-width="2"/>'
       '<text x="104" y="128" fill="white">O</text><text x="336" y="116" fill="white">P</text><text x="219" y="128" fill="white">M</text>'
       '<text x="124" y="44" fill="white">T1</text><text x="124" y="186" fill="white">T2</text></svg>')
ANS = ("**رسم المماسين من نقطة P خارج الدائرة**\n\n" + SVG + "\n\n"
       "1. نصل O بـ P ونعيّن M منتصف [OP].\n\n2. نرسم دائرة مركزها M ونصف قطرها MO، فتقطع الدائرة الأصلية في T1 و T2.\n\n"
       "3. نصل P بـ T1 وبـ T2: هما المماسان.\n\n4. البرهان: الزاوية OT1P محيطية مرسومة على القطر [OP]، إذاً \\(\\widehat{OT_1P}=90^\\circ\\)، فـ (PT1) ⟂ (OT1)، إذاً (PT1) مماس.\n\n"
       "5. بنفس الطريقة (PT2) مماس، و \\(PT_1 = PT_2 = \\sqrt{OP^2 - r^2}\\).\n\n6. مثال: إذا OP = 10 و r = 6 فإن \\(PT = \\sqrt{100-36} = 8\\).")
def stream(route):
    body = "".join("data: " + json.dumps({"t": ANS[i:i + 40]}) + "\n\n" for i in range(0, len(ANS), 40)) + "data: " + json.dumps({"done": True}) + "\n\n"
    route.fulfill(status=200, headers={"content-type": "text/event-stream"}, body=body)
with sync_playwright() as p:
    b = p.chromium.launch(); ctx = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    ctx.add_init_script("window.__ss=[];speechSynthesis.speak=function(u){window.__ss.push(u.text);setTimeout(()=>u.onend&&u.onend(),1800)};")
    ctx.route("**/cdn.jsdelivr.net/**", lambda r: r.fulfill(status=200, body=""))
    ctx.route("**/api/**", lambda r: r.fulfill(status=404, content_type="application/json", body="{}"))
    ctx.route("**/api/vision/solve-document-stream", stream)
    pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto("http://localhost:5063/assistant.html", wait_until="domcontentloaded"); pg.wait_for_timeout(2500)
    pg.fill("#q", "ارسم المماسين من نقطة P تبعد 10 عن مركز دائرة نصف قطرها 6 مع البرهان"); pg.click("#send")
    ok = True
    def check(c, w):
        global ok; print(("PASS " if c else "FAIL ") + w); ok = ok and c
    pg.wait_for_selector("#hpin svg", timeout=15000)
    check(pg.evaluate("document.getElementById('hb').classList.contains('pinned')"), "the drawing is pinned in the lower part of the board")
    hits = set()
    for _ in range(140):
        pg.wait_for_timeout(100)
        near = pg.evaluate("""(()=>{const r=document.getElementById('nptr');if(!r||document.getElementById('npt').style.display==='none')return null;
          const x=+r.getAttribute('cx'),y=+r.getAttribute('cy');let best=null;
          document.querySelectorAll('#hpin text').forEach(t=>{const b=t.getBoundingClientRect(),d=Math.hypot(b.left+b.width/2-x,b.top+b.height/2-y);if(d<14)best=t.textContent.trim()});return best})()""")
        if near: hits.add(near)
    print("   the pointer rested on:", sorted(hits))
    check({"O", "T2"} <= hits or len(hits) >= 3, "the long pointer goes to the points Nabil names in the drawing")
    st = pg.evaluate("[document.getElementById('hbt').scrollTop, document.getElementById('hbt').scrollHeight, document.getElementById('hbt').clientHeight]")
    check(st[0] > 0 and st[0] + st[2] >= st[1] - 30, f"the board followed the writing to the last line {st}")
    check(pg.locator("#hpin svg").is_visible(), "and the drawing is still in view at the end")
    # a classic construction asked in general: Nabil draws it himself (ruler and compass, with proof), no server call
    calls = []; pg.on("request", lambda r: calls.append(r.url) if "/api/vision" in r.url else None)
    pg.fill("#q", "ارسم المماسين من نقطة خارج دائرة"); pg.click("#send")
    hits2 = set()
    for _ in range(220):
        pg.wait_for_timeout(100)
        near = pg.evaluate("""(()=>{const r=document.getElementById('nptr');if(!r||document.getElementById('npt').style.display==='none')return null;
          const x=+r.getAttribute('cx'),y=+r.getAttribute('cy');let best=null;
          document.querySelectorAll('#hsvg text').forEach(t=>{const b=t.getBoundingClientRect(),d=Math.hypot(b.left+b.width/2-x,b.top+b.height/2-y);if(d<16)best=t.textContent.trim()});return best})()""")
        if near: hits2.add(near)
    print("   construction: pointer rested on", sorted(hits2), "server calls", len(calls))
    check(len(calls) == 0 and pg.locator("#hsvg circle").count() >= 2, "a classic construction is drawn by Nabil himself step by step (no server, free)")
    check(len(hits2) >= 3, "and the pointer follows the points he names there too")
    check(not errs, "no page errors " + str(errs[:2]))
    print("ALL PASS" if ok else "SOME FAILED"); b.close()

web.terminate()
