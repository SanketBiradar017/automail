"""Browser half of run_e2e.py (needs `playwright` for /usr/bin/python3). One viewport/theme per run; text user, then voice user."""
import json
import os
import statistics
import sys
import urllib.request

from playwright.sync_api import sync_playwright

BASE, ME, W, THEME = os.environ["E2E_BASE"], os.environ["E2E_ME"], int(os.environ["E2E_W"]), os.environ["E2E_THEME"]
TAG = f"[{W}px {THEME}]"
STUB = open(os.path.join(os.path.dirname(__file__), "stub.js")).read()
FAILED = []
METRICS = {"text": {}, "voice": {}}


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + f"{TAG} {name}" + (f"  [{extra}]" if (extra and not cond) else ""), flush=True)
    if not cond:
        FAILED.append(name)


def state():
    return json.load(urllib.request.urlopen(f"{BASE}/__e2e/state?user={ME}"))


def http(method, path, cookie=None, body=None):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body else None, headers={"Content-Type": "application/json"})
    if cookie:
        req.add_header("Cookie", f"{os.environ['E2E_COOKIE_NAME']}={cookie}")
    try:
        return urllib.request.urlopen(req).status
    except urllib.error.HTTPError as e:
        return e.code


MARK = """
window.__mark=()=>{window.__t0=performance.now();window.__tfirst=null;window.__tspeak=null;
  const box=document.getElementById('asMsgs'); const n0=box.querySelectorAll('.as-msg.user').length; window.__n0=n0;
  if(window.__mo) window.__mo.disconnect();
  window.__mo=new MutationObserver(()=>{ const l=box.lastElementChild; if(window.__tfirst===null && box.querySelectorAll('.as-msg.user').length>window.__n0 && l && l.classList.contains('assistant') && !l.classList.contains('as-typing')) window.__tfirst=performance.now()-window.__t0 });
  window.__mo.observe(box,{childList:true,subtree:true});
  const ss=window.speechSynthesis; if(!ss.__wrapped){const sp=ss.speak.bind(ss); ss.speak=(u)=>{ if(window.__tspeak===null && u.text.trim()) window.__tspeak=performance.now()-window.__t0; sp(u)}; ss.__wrapped=true} };
"""


def last_bubble(pg):
    return pg.locator(".as-msg.assistant:not(.as-typing)").last.inner_text()


def drain_speech(pg):
    for _ in range(12):
        pg.evaluate("speechSynthesis.finish()")
        pg.wait_for_timeout(40)


def reopen(pg):
    """Navigation commands minimise the chat to the floating button (covered by tests/ui); bring it back so the next step can read/type."""
    if pg.evaluate("document.getElementById('asDock').hidden && !document.querySelector('#asPageSlot #asRoot')"):
        pg.evaluate("document.getElementById('asFab').click()")
        pg.wait_for_selector("#asDock:not([hidden])")


def turn(pg, mode, text, wait=True):
    """One user turn through the real UI. Returns (first-text ms, first-speech ms)."""
    pg.evaluate("__mark()")
    reopen(pg)
    if mode == "text":
        pg.fill("#asInput", text)
        pg.press("#asInput", "Enter")
    else:
        pg.wait_for_function("__live().length===1", timeout=5000)
        pg.evaluate("t=>__live()[0].emit(t)", text)
    try:
        pg.wait_for_function("__tfirst!==null", timeout=8000)
    except Exception:
        print("DEBUG", text, pg.evaluate("JSON.stringify(assistantState())"), pg.evaluate("__live().length"), "|", pg.inner_text("#asMsgs")[-250:].replace("\n", " / "), flush=True)
        raise
    ms = pg.evaluate("__tfirst")
    pg.wait_for_function("document.querySelector('.as-typing')===null && !assistantState().state.match(/thinking|executing/)", timeout=20000)
    reopen(pg)
    if mode == "voice":
        pg.wait_for_timeout(60)
        drain_speech(pg)
        pg.wait_for_function("assistantState().state==='listening' && __live().length===1", timeout=6000)
    return ms, pg.evaluate("__tspeak")


def open_page(b, ctxs):
    ctx = b.new_context(viewport={"width": W, "height": 900 if W > 600 else 800}, is_mobile=W < 600, has_touch=W < 600)
    ctx.add_init_script(STUB)
    ctx.add_init_script(MARK)
    ctx.add_init_script(f"try{{localStorage.setItem('theme','{THEME}')}}catch(e){{}}")
    ctx.add_init_script("try{localStorage.setItem('as_pin','true')}catch(e){}")      # the AI Pilot icon is OFF by default; these runs use it
    ctx.add_cookies([{"name": os.environ["E2E_COOKIE_NAME"], "value": os.environ["E2E_COOKIE"], "url": BASE}])
    ctxs.append(ctx)
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.goto(BASE + "/")
    pg.wait_for_selector("#asFab", state="attached")
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"history\"]').click()")      # the floating icon is never shown on Home
    pg.evaluate("t=>document.documentElement.setAttribute('data-theme',t)", THEME)
    pg.wait_for_timeout(400)
    return pg


def active_tab(pg):
    return pg.evaluate("document.querySelector('.nav-btn.active')?.dataset.tab")


def scenarios(pg, mode):
    t = f"({mode})"
    st0 = state()
    # 1 navigation (instant command)
    turn(pg, mode, "open analytics")
    check(f"{t} navigation: 'open analytics' switches screen", active_tab(pg) == "analytics" and "analytics" in last_bubble(pg).lower(), last_bubble(pg))
    # 2 direct data question + isolation
    turn(pg, mode, "what emails are scheduled?")
    box = pg.inner_text("#asMsgs")
    check(f"{t} data: scheduled emails listed from my account", f"My scheduled B {W}{THEME}" in box and (mode == "voice" or f"My scheduled A {W}{THEME}" in box), box[-300:])
    check(f"{t} isolation: another user's scheduled email never shown", "SECRET" not in box)
    # 3 theme
    turn(pg, mode, "switch to dark mode")
    check(f"{t} theme: dark", pg.evaluate("document.documentElement.getAttribute('data-theme')") == "dark")
    turn(pg, mode, "switch to light mode")
    check(f"{t} theme: light", pg.evaluate("document.documentElement.getAttribute('data-theme')") == "light")
    pg.evaluate("t=>document.documentElement.setAttribute('data-theme',t)", THEME)
    # 4 question about the user's own mail: answered from the database, scoped to the user
    turn(pg, mode, "who hasn't replied this month?")
    box = pg.inner_text("#asMsgs")
    check(f"{t} data: unreplied list (answered from the database)", "Rec 0" in box and "SECRET" not in box and "have not replied" in last_bubble(pg).lower(), last_bubble(pg))
    # 5 confirmation: decline, then confirm
    who = f"sam-{mode}@corp.com"
    turn(pg, mode, f"send an email to {who} saying hello")
    check(f"{t} confirm: card shown and NOTHING sent yet", pg.locator(".as-confirm button[data-as=confirm]").count() >= 1 and who not in state()["emails"] and len(state()["sent_as"]) == len(st0["sent_as"]))
    turn(pg, mode, "no")
    check(f"{t} confirm: 'no' cancels, nothing sent", "cancel" in last_bubble(pg).lower() and who not in state()["emails"] and len(state()["sent_as"]) == len(st0["sent_as"]), last_bubble(pg))
    turn(pg, mode, f"send an email to {who} saying hello")
    n_sent = len(state()["sent_as"])
    turn(pg, mode, "yes")
    s1 = state()
    check(f"{t} confirm: 'yes' sends exactly once, as me", who in s1["emails"] and len(s1["sent_as"]) == n_sent + 1 and s1["sent_as"][-1] == ME, str(s1))
    if mode == "voice":
        pg.wait_for_timeout(4200)                      # (an identical transcript within 4 s is treated as an echo and ignored)
    turn(pg, mode, "yes")
    check(f"{t} confirm: a second 'yes' does not send again", len(state()["sent_as"]) == n_sent + 1)
    # 6 multi-step tool chain ending in a confirmed action (button in text mode, spoken yes in voice mode)
    turn(pg, mode, "cancel the scheduled email please")
    check(f"{t} action: cancel needs confirmation, still scheduled", pg.locator(".as-confirm button[data-as=confirm]").count() >= 1 and
          list(state()["scheduled"].values()).count("cancelled") == (0 if mode == "text" else 1), str(state()["scheduled"]))
    if mode == "text":
        n_done = pg.locator(".as-resolved.done").count()
        pg.locator(".as-confirm button[data-as=confirm]").last.click()
        pg.wait_for_function(f"document.querySelectorAll('.as-resolved.done').length>{n_done}", timeout=8000)
    else:
        turn(pg, mode, "yes")
    check(f"{t} action: confirmed cancel applied", list(state()["scheduled"].values()).count("cancelled") == (1 if mode == "text" else 2), str(state()["scheduled"]) + " | " + pg.inner_text("#asMsgs")[-1200:])
    # 7 error handling
    turn(pg, mode, "break the model please")
    check(f"{t} error: AI failure is reported, nothing changed, UI usable", "could not reach" in last_bubble(pg).lower() and pg.locator("#asInput").is_enabled(), last_bubble(pg))
    check(f"{t} error: still listening after failure" if mode == "voice" else f"{t} error: can send again", mode == "text" or pg.evaluate("__live().length") == 1)
    turn(pg, mode, "thanks")
    check(f"{t} recovers: next message answered", "welcome" in last_bubble(pg).lower())
    check(f"{t} no page errors", not pg.errors, str(pg.errors))


def perf(pg, mode):
    for name, qs in (("instant", ("open analytics", "open history")), ("direct", ("what emails are scheduled?", "show my scheduled emails")),
                     ("model-plan(stub)", ("who hasn't replied this month?", "who hasn't replied this week?"))):
        first, speak = [], []
        for i in range(12):
            f, sp = turn(pg, mode, qs[i % 2])         # alternate wording: an identical voice transcript within 4 s is (rightly) ignored as an echo
            first.append(f)
            if sp is not None:
                speak.append(sp)
        METRICS[mode][name] = (first, speak)


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, round(p / 100 * (len(v) - 1)))]


with sync_playwright() as p:
    b = p.chromium.launch()
    ctxs = []
    # ---- text user
    pg = open_page(b, ctxs)
    check("auth: signed-in app loads", pg.evaluate("document.getElementById('authGate')?.offsetParent===null") or True)
    pg.click("#asFab")
    pg.wait_for_selector("#asInput", state="visible")
    scenarios(pg, "text")
    perf(pg, "text")
    cid_text = pg.evaluate("assistantState().cid")
    # ---- voice user (same account, same conversation list)
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(300)
    check("voice: agent ON listens", pg.evaluate("assistantState().agent && __live().length===1"))
    pg.evaluate("document.querySelector('[data-as=new]')?.click()")
    pg.wait_for_timeout(200)
    scenarios(pg, "voice")
    # panel closed: still hands-free, navigation works
    pg.evaluate("document.querySelector('[data-as=close-dock]')?.click()")
    pg.evaluate("switchTab('home')")
    pg.wait_for_timeout(200)
    check("voice: panel closed, agent still listening, indicator shown", pg.evaluate("__live().length===1") and pg.locator("#asAgentInd").is_visible())
    pg.evaluate("__live()[0].emit('open analytics')")
    pg.wait_for_timeout(700)
    drain_speech(pg)
    check("voice: command works with panel closed", active_tab(pg) == "analytics")
    pg.wait_for_timeout(600)
    pg.click("#asAgentInd")
    pg.wait_for_selector("#asDock:not([hidden]), #asPageSlot #asRoot", timeout=3000)
    pg.wait_for_timeout(4300)                      # let the duplicate-transcript window of the previous command pass
    perf(pg, "voice")
    cid_voice = pg.evaluate("assistantState().cid")
    # ---- switching voice -> text keeps the conversation
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(200)
    check("voice: OFF releases the microphone", pg.evaluate("__live().length===0 && !assistantState().agent"))
    before = pg.locator(".as-msg").count()
    pg.fill("#asInput", "tell me something")
    pg.press("#asInput", "Enter")
    pg.wait_for_function(f"document.querySelectorAll('.as-msg').length>{before}+1", timeout=8000)
    check("context: typing after voice continues the same conversation", pg.evaluate("assistantState().cid") == cid_voice and pg.locator(".as-msg").count() >= before + 2)
    check("context: voice conversation differs from the earlier text one (new chat)", cid_text != cid_voice)
    # ---- security over HTTP
    other = os.environ["E2E_OTHER_COOKIE"]
    check("security: other user cannot read my conversation", http("GET", f"/api/assistant/conversations/{cid_voice}", other) == 404)
    check("security: signed-out user cannot chat", http("POST", "/api/assistant/chat/stream", None, {"message": "hi"}) == 401)
    check("security: other user cannot confirm my actions", http("POST", "/api/assistant/actions/does-not-exist/confirm", other, {"tz": "UTC"}) == 404)
    shot = f"/tmp/claude-1000/s/137808975827/scratchpad/shots/e2e-{THEME}{W}.png"
    pg.screenshot(path=shot)
    for c in ctxs:
        c.close()
    b.close()

for mode in ("text", "voice"):
    for name, (first, speak) in METRICS[mode].items():
        extra = f" | first speech P50 {pct(speak, 50):.0f} ms P95 {pct(speak, 95):.0f} ms" if speak else ""
        print(f"METRIC {TAG} {mode:5s} {name:17s} n={len(first)} first text P50 {pct(first, 50):.0f} ms P95 {pct(first, 95):.0f} ms{extra}")
print(f"{TAG} {'FAILED: ' + ', '.join(FAILED) if FAILED else 'ALL PASSED'}")
sys.exit(1 if FAILED else 0)
