"""A new student registers himself on the phone page, chooses his own password, is logged in, and reaches the board."""
import os, sys, tempfile, threading, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["NABIL_MAX_STUDENTS"] = "2"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main, uvicorn
server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=8767, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start(); time.sleep(2.5)
from playwright.sync_api import sync_playwright
ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w); ok = ok and c
errs = []
U = "http://127.0.0.1:8767"
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(U + "/"); pg.wait_for_selector("#loginForm:not([hidden])")
    pg.click("#toRegister"); pg.wait_for_selector("#regForm:not([hidden])")
    pg.fill("#regName", "محمد عمر"); pg.select_option("#regGrade", "12"); pg.fill("#regUser", "Mohammad12")
    pg.fill("#regPass", "kimya2026"); pg.fill("#regPass2", "kimya2025"); pg.click("#regForm button[type=submit]"); pg.wait_for_timeout(400)
    check("متطابقين" in pg.inner_text("#regMsg"), "mismatched passwords are caught")
    pg.fill("#regPass2", "kimya2026"); pg.screenshot(path="/tmp/reg.png")
    pg.click("#regForm button[type=submit]"); pg.wait_for_selector("#loginVeil", state="hidden", timeout=8000)
    check("محمد عمر" in pg.inner_text("#quotaWho"), "registered and logged in at once, with his own password (no temporary one)")
    me = pg.evaluate("fetch('/api/me').then(r=>r.json())")
    check(me["must_change_password"] is False and me["grade"] == 12, "no forced password change; grade saved")
    pg.goto(U + "/board"); pg.wait_for_timeout(1200)
    check(pg.eval_on_selector("#lesson", "e=>e.options.length") > 0, "he reaches the lesson board")
    # log out, log back in with his password
    pg.evaluate("fetch('/api/auth/logout',{method:'POST'})")
    r = pg.request.post(U + "/api/auth/login", data={"username": "mohammad12", "password": "kimya2026"})
    check(r.ok, "he logs in again later with the password he chose")
    r = pg.request.post(U + "/api/auth/register", data={"username": "mohammad12", "password": "123456", "display_name": "x y"})
    check(r.status == 400, "a taken username is refused")
    pg.request.post(U + "/api/auth/register", data={"username": "second", "password": "123456", "display_name": "a b"})
    r = pg.request.post(U + "/api/auth/register", data={"username": "third", "password": "123456", "display_name": "c d"})
    check(r.status == 403, "when the trial places are full, no more accounts")
    b.close()
check(not errs, "no page errors " + str(errs[:2]))
server.should_exit = True
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
