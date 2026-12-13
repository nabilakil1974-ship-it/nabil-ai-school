"""Browser test of the teacher's admin page: token, create a student (temporary password shown), list, top-up, disable."""
import os, sys, tempfile, threading, time
os.environ["NABIL_ALLOW_SQLITE"] = "1"; os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ["NABIL_ADMIN_TOKEN"] = "teacher-secret-123"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main, uvicorn
server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=8766, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start(); time.sleep(2.5)
from playwright.sync_api import sync_playwright
ok = True
def check(c, w):
    global ok; print(("PASS " if c else "FAIL ") + w); ok = ok and c
errs = []
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto("http://127.0.0.1:8766/admin")
    pg.fill("#tok", "wrong"); pg.click("#tf button"); pg.wait_for_timeout(800)
    check("غلط" in pg.inner_text("#tm"), "a wrong token is refused")
    pg.fill("#tok", "teacher-secret-123"); pg.click("#tf button"); pg.wait_for_selector("#app:not([hidden])")
    pg.fill("#nu", "mohammad"); pg.fill("#nn", "محمد عمر"); pg.fill("#ng", "12"); pg.click("#nf button")
    pg.wait_for_selector("#nm .pw"); pw = pg.inner_text("#nm .pw")
    check(len(pw) >= 8, "a student is created and his temporary password shown")
    pg.wait_for_selector(".st[data-id]"); check("محمد عمر" in pg.inner_text("#list"), "he appears in the list")
    pg.click(".st button[data-a=top]"); pg.wait_for_timeout(800)
    check("/30" in pg.inner_text("#list"), "top-up adds 10 questions today (20 + 10)")
    pg.click(".st button[data-a=off]"); pg.wait_for_timeout(800)
    check("موقوف" in pg.inner_text("#list"), "a student can be disabled")
    pg.click(".st button[data-a=on]"); pg.wait_for_timeout(800)
    # the student logs in on the main page with the temporary password and must change it
    s = b.new_page(viewport={"width": 390, "height": 844})
    s.goto("http://127.0.0.1:8766/")
    s.wait_for_timeout(1200)
    r = s.request.post("http://127.0.0.1:8766/api/auth/login", data={"username": "mohammad", "password": pw})
    check(r.ok and r.json().get("must_change_password") is True, "the student can log in and is asked to change the password")
    pg.screenshot(path="/tmp/admin.png", full_page=True)
    b.close()
check(not errs, "no page errors " + str(errs[:2]))
server.should_exit = True
print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
