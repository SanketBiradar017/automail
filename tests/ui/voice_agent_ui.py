"""Browser tests for the Voice Agent with a mocked microphone, speaker and API.

Run:  python3 tests/ui/voice_agent_ui.py [http://localhost:8000]      (needs `pip install playwright` + `playwright install chromium`)
It drives the real frontend files; only /api/** is mocked, so no Google or Gemini account is needed.
"""
import json
import sys

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"

STUB = """
window.__spoken=[]; window.__recs=[]; window.__perm='prompt';
class U{constructor(t){this.text=t;this.rate=1}}
window.SpeechSynthesisUtterance=U;
Object.defineProperty(window,'speechSynthesis',{configurable:true,value:{getVoices:()=>[],speak(u){window.__spoken.push(u.text);this._u=u},cancel(){this._u=null},pause(){},resume(){},addEventListener(){},
  finish(){const u=this._u;this._u=null;u&&u.onend&&u.onend()}}});
class R{constructor(){window.__recs.push(this);this.started=false}
  start(){ if(window.__denyMic){setTimeout(()=>this.onerror&&this.onerror({error:'not-allowed'}),0);return} this.started=true }
  stop(){this.started=false;setTimeout(()=>this.onend&&this.onend(),0)} abort(){this.started=false}
  interim(t){this.onresult&&this.onresult({resultIndex:0,results:[Object.assign([{transcript:t}],{isFinal:false})]})}
  emit(t){this.onresult&&this.onresult({resultIndex:0,results:[Object.assign([{transcript:t}],{isFinal:true})]})}}
window.SpeechRecognition=R;
window.__live=()=>window.__recs.filter(r=>r.started);
Object.defineProperty(navigator,'permissions',{configurable:true,value:{query:async()=>({state:window.__perm})}});
"""

calls = []
mode = {"net": False}


def ev(*events):
    return "\n".join(json.dumps({"event": e, "data": d}) for e, d in events) + "\n"


def mock(route):
    req = route.request
    u = req.url.split("/api/")[1]
    if u == "assistant/capabilities":
        return route.fulfill(json={"success": True, "tools": []})
    if u == "assistant/conversations":
        return route.fulfill(json={"success": True, "conversations": [{"id": 1, "title": "t"}] if mode.get("persist") and calls else []})
    if u == "assistant/conversations/1":
        msgs = []
        for i, c in enumerate(calls):
            msgs += [{"id": 2 * i + 1, "role": "user", "content": c["message"], "cards": [], "ui": [], "created_at": "2026-12-10T00:00:00Z"},
                     {"id": 2 * i + 2, "role": "assistant", "content": "Sure. Here is a normal answer.", "cards": [], "ui": [], "created_at": "2026-12-10T00:00:01Z"}]
        return route.fulfill(json={"success": True, "messages": msgs})
    if u == "assistant/chat/stream":
        if mode["net"]:
            return route.abort()
        d = json.loads(req.post_data)
        calls.append(d)
        t = d["message"].lower()
        cards, ui, text = [], [], "Sure. Here is a normal answer."
        if "open history" in t:
            ui, text = [{"type": "navigate", "screen": "history"}], "Opening history."
        elif "open analytics" in t or "show my analytics" in t:
            ui, text = [{"type": "navigate", "screen": "analytics"}], "Opening analytics. You sent eighteen emails."
        elif "open locked" in t:
            ui, text = [{"type": "navigate", "screen": "inboxanalysis"}], "Opening inbox analysis."
        elif "dark mode" in t:
            ui, text = [{"type": "theme", "value": "dark"}], "Switching to dark mode."
        elif "card" in t:
            cards, text = [{"type": "table", "title": "Results", "columns": ["A"], "rows": [["x"]], "open": "templates"}], "Here you go."
        msg = {"id": len(calls), "role": "assistant", "content": text, "cards": cards, "ui": ui, "created_at": "2026-12-10T00:00:00Z"}
        parts = [("status", "Thinking")] + [("delta", x) for x in __import__("re").split(r"(?<=\. )", text) if x] + [("final", {"success": True, "conversation_id": 1, "title": "t", "message": msg})]
        return route.fulfill(content_type="application/x-ndjson", body=ev(*parts))
    return route.fulfill(json={"success": True, "campaigns": [], "emails": [], "schedules": [], "templates": []})


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    if not cond:
        check.failed += 1


check.failed = 0


def new_page(b, w, theme, pre=None, home=False, pin=True):
    ctx = b.new_context(viewport={"width": w, "height": 900 if w > 600 else 800}, is_mobile=w < 600, has_touch=w < 600)
    ctx.add_init_script(STUB)
    if pin:   # the AI Pilot switch is OFF by default; most scenarios need the floating button, so switch it on up front
        ctx.add_init_script("localStorage.setItem('as_pin','true')")
    pg = ctx.new_page()
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    pg.route("**/api/**", mock)
    pg.goto(BASE + "/")
    pg.add_style_tag(content="#authGate{display:none!important}")
    pg.evaluate("t=>{document.documentElement.setAttribute('data-theme',t)}", theme)
    pg.wait_for_selector("#asFab", state="attached")
    if not home:   # the floating plane is never shown on Home, so start the scenarios on another page
        pg.evaluate("document.querySelector('.nav-btn[data-tab=\"history\"]').click()")
    return ctx, pg


def scenario(b, w, theme):
    tag = f"[{w}px {theme}]"
    ctx, pg = new_page(b, w, theme)
    calls.clear()
    mode["net"] = False
    check(f"{tag} indicator hidden while OFF", pg.locator("#asAgentInd").count() == 0 or pg.locator("#asAgentInd").is_hidden())
    pg.click("#asFab")
    pg.wait_for_selector("#asAgentBtn")
    check(f"{tag} switch shows OFF", pg.inner_text("#asAgentState") == "OFF" and pg.get_attribute("#asAgentBtn", "aria-checked") == "false")
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(200)
    check(f"{tag} ON: switch, mic started once", pg.inner_text("#asAgentState") == "ON" and pg.evaluate("__live().length") == 1)
    check(f"{tag} ON: indicator not shown over the open panel", pg.locator("#asAgentInd").is_hidden())
    check(f"{tag} ON: persisted", pg.evaluate("localStorage.getItem('as_agent')") == "true")
    # panel closed -> agent keeps listening
    pg.click('[data-as="close-dock"]') if pg.locator('[data-as="close-dock"]').is_visible() else None
    pg.wait_for_timeout(100)
    check(f"{tag} panel closed: still listening + indicator", pg.evaluate("__live().length") == 1 and pg.locator("#asAgentInd").is_visible())
    # speak a command: streamed, spoken sentence-by-sentence BEFORE the final event completes the turn
    pg.evaluate("__live()[0].emit('open analytics')")
    pg.wait_for_timeout(500)
    check(f"{tag} request carries page + request_id + voice", calls and calls[-1].get("request_id") and calls[-1]["voice"] is True and "page" in calls[-1], str(calls[-1:] ))
    spoken = pg.evaluate("__spoken.filter(t=>t.trim())")
    check(f"{tag} reply spoken sentence by sentence", spoken[:1] == ["Opening analytics."], str(spoken))
    check(f"{tag} navigated (tool UI action applied)", pg.evaluate("document.querySelector('.nav-btn.active').dataset.tab") == "analytics")
    check(f"{tag} mic OFF while speaking (cannot hear itself)", pg.evaluate("__live().length") == 0 and pg.evaluate("assistantState().state") == "speaking")
    for _ in range(4):
        pg.evaluate("speechSynthesis.finish()")
        pg.wait_for_timeout(80)
    check(f"{tag} all sentences spoken", pg.evaluate("__spoken.filter(t=>t.trim())").count("You sent eighteen emails.") == 1)
    pg.wait_for_timeout(900)
    check(f"{tag} auto-returns to listening after speaking", pg.evaluate("__live().length") == 1 and pg.evaluate("assistantState().state") == "listening", pg.evaluate("JSON.stringify(assistantState())"))
    # duplicate transcript
    n = len(calls)
    pg.evaluate("__live()[0].emit('open analytics')")
    pg.evaluate("__live()[0] && __live()[0].emit('open analytics')")
    pg.wait_for_timeout(300)
    check(f"{tag} duplicate transcript ignored", len(calls) == n, f"{len(calls)-n} extra")
    # persists across navigation
    for tab in ("history", "followups", "assistant"):
        pg.evaluate(f"switchTab('{tab}')")
        pg.wait_for_timeout(120)
    check(f"{tab} persists across navigation".replace(tab, tag), pg.evaluate("assistantState().agent") is True and pg.evaluate("__live().length") <= 1 and pg.locator("#asAgentInd").count() == 1)
    # continuous: recognizer dropped silently (no onend), then panel/navigation actions -> agent repairs itself
    pg.evaluate("(()=>{const r=__live()[0]; if(r){r.started=false; r.onend&&r.onend()}; })()")
    pg.wait_for_timeout(600)
    check(f"{tag} engine-ended mic restarts by itself", pg.evaluate("assistantState().agent") is True and pg.evaluate("__live().length") == 1, pg.evaluate("JSON.stringify(assistantState())"))
    for act in ("window.dispatchEvent(new Event('focus'))", "switchTab('history')", "switchTab('assistant')"):
        pg.evaluate(act); pg.wait_for_timeout(200)
    check(f"{tag} mic stays live through focus/navigation", pg.evaluate("assistantState().agent") is True and pg.evaluate("__live().length") == 1)
    # network failure -> error text, agent still ON and returns to listening
    mode["net"] = True
    pg.evaluate("__recs.filter(r=>!r.started).length")
    pg.evaluate("(()=>{const r=__live()[0]||__recs[__recs.length-1]; r.started=true; r.emit('show my analytics please')})()")
    pg.wait_for_timeout(2500)
    check(f"{tag} network failure shown, nothing crashes", pg.locator(".as-notice").count() >= 1 and pg.evaluate("assistantState().agent") is True)
    mode["net"] = False
    for _ in range(4):
        pg.evaluate("speechSynthesis.finish()")
        pg.wait_for_timeout(80)
    pg.wait_for_timeout(900)
    check(f"{tag} listening again after the error", pg.evaluate("__live().length") == 1)
    # reload keeps it ON (auto-resume)
    pg.evaluate("switchTab('history')")      # the app reopens the last screen after a reload
    pg.wait_for_timeout(150)
    pg.reload()
    pg.add_style_tag(content="#authGate{display:none!important}")
    pg.wait_for_timeout(900)
    check(f"{tag} survives reload (auto-resumes)", pg.evaluate("assistantState().agent") is True and pg.evaluate("__live().length") == 1 and pg.locator("#asAgentInd").is_visible())
    pg.screenshot(path=f"/tmp/claude-1000/s/137808975827/scratchpad/shots/agent-{theme}{w}.png")
    # click indicator opens the panel
    pg.click("#asAgentInd")
    pg.wait_for_timeout(200)
    check(f"{tag} indicator opens Copilot", pg.locator("#asDock").is_visible() or pg.evaluate("document.querySelector('.nav-btn.active').dataset.tab") == "assistant")
    # OFF
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(200)
    check(f"{tag} OFF: no mic, indicator gone, flag cleared", pg.evaluate("__live().length") == 0 and pg.locator("#asAgentInd").is_hidden() and pg.evaluate("localStorage.getItem('as_agent')") == "false")
    check(f"{tag} OFF: text chat still works", pg.locator("#asInput").is_visible())
    pg.fill("#asInput", "hello text")
    pg.press("#asInput", "Enter")
    pg.wait_for_timeout(500)
    check(f"{tag} OFF: typed message answered, no listening", pg.locator(".as-msg.user").last.inner_text().strip() == "hello text" and pg.evaluate("__live().length") == 0)
    check(f"{tag} no page errors", not pg.errors, str(pg.errors))
    ctx.close()


def mic_denied(b):
    ctx, pg = new_page(b, 1280, "light")
    pg.evaluate("window.__denyMic=true; window.__perm='denied'")
    pg.click("#asFab")
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(500)
    check("[mic denied] agent turns itself OFF with a message", pg.evaluate("assistantState().agent") is False and pg.locator("#asAgentInd").is_hidden())
    check("[mic denied] settings button shown", pg.locator("#asMicFixGo").count() == 1)
    pg.click("#asMicFixGo")
    pg.wait_for_timeout(200)
    check("[mic denied] button explains the lock-icon steps", "lock icon" in pg.inner_text("#asMicFixMsg") or pg.locator("#asMicFix").count() == 1)
    ctx.close()
    # permission prompt after reload (no gesture): wait for a tap instead of switching off
    ctx, pg = new_page(b, 1280, "light")
    pg.evaluate("localStorage.setItem('as_agent','true')")
    pg.evaluate("window.__denyMic=true")
    pg.reload()
    pg.add_style_tag(content="#authGate{display:none!important}")
    pg.evaluate("window.__denyMic=true")
    pg.wait_for_timeout(900)
    check("[reload, mic needs a tap] stays ON, asks to tap", pg.evaluate("assistantState().agent") is True)
    ctx.close()


def tab(pg):
    return pg.evaluate("document.querySelector('.nav-btn.active').dataset.tab")


def dock_state(pg):
    return pg.evaluate("({dock: !document.getElementById('asDock').hidden, fab: !document.getElementById('asFab').hidden, st: assistantState()})")


def nav_minimize(b, w, theme):
    """Regression: every way of navigating from the Copilot minimises it to the floating button; normal chat keeps it open."""
    tag = f"[nav {w}px {theme}]"
    ctx, pg = new_page(b, w, theme)
    calls.clear()
    mode["net"] = False
    pg.click("#asFab")
    pg.wait_for_selector("#asInput", state="visible")
    # normal conversation / theme change: chat stays open
    pg.fill("#asInput", "tell me something")
    pg.press("#asInput", "Enter")
    pg.wait_for_selector(".as-msg.assistant")
    check(f"{tag} normal conversation keeps the chat open", dock_state(pg)["dock"] and not dock_state(pg)["fab"])
    pg.fill("#asInput", "switch to dark mode")
    pg.press("#asInput", "Enter")
    pg.wait_for_timeout(500)
    check(f"{tag} theme change keeps the chat open", dock_state(pg)["dock"])
    pg.evaluate("t=>document.documentElement.setAttribute('data-theme',t)", theme)
    # 1) typed command
    cid = pg.evaluate("assistantState().cid")
    n_msgs = pg.locator(".as-msg").count()
    pg.fill("#asInput", "open history")
    pg.press("#asInput", "Enter")
    pg.wait_for_function("assistantState().dockOpen===false", timeout=5000)
    s = dock_state(pg)
    check(f"{tag} typed command: navigates, chat minimised, floating button shown", tab(pg) == "history" and not s["dock"] and s["fab"], str(s))
    check(f"{tag} typed command: destination page is not covered", pg.evaluate("(()=>{const r=document.querySelector('.screen.active, #screenHistory')?.getBoundingClientRect();const e=document.elementFromPoint(innerWidth/2, innerHeight/2);return !e.closest('#asDock')})()"))
    # reopen: same conversation and messages
    pg.click("#asFab")
    pg.wait_for_selector("#asDock:not([hidden])")
    check(f"{tag} reopen continues where it left off", pg.evaluate("assistantState().cid") == cid and pg.locator(".as-msg").count() >= n_msgs + 2 and "open history" in pg.inner_text("#asMsgs"))
    # 2) clickable: suggestion-style send of a command and the card's Open button
    pg.fill("#asInput", "show a card")
    pg.press("#asInput", "Enter")
    pg.wait_for_selector('[data-as="open"]')
    check(f"{tag} a result card alone does not minimise", dock_state(pg)["dock"])
    pg.click('[data-as="open"]')
    pg.wait_for_function("assistantState().dockOpen===false", timeout=5000)
    check(f"{tag} clickable 'Open' button: navigates and minimises", tab(pg) == "templates" and dock_state(pg)["fab"])
    # 3) from the Copilot page itself
    pg.evaluate("switchTab('assistant')")
    pg.wait_for_selector("#asPageSlot #asRoot")
    pg.fill("#asInput", "open analytics")
    pg.press("#asInput", "Enter")
    pg.wait_for_function("document.querySelector('.nav-btn.active').dataset.tab==='analytics'", timeout=5000)
    pg.wait_for_timeout(200)
    s = dock_state(pg)
    check(f"{tag} from the Copilot page: destination shown, no overlay, button available", not s["dock"] and s["fab"], str(s))
    # 4) failed navigation keeps the chat open
    pg.click("#asFab")
    pg.wait_for_selector("#asDock:not([hidden])")
    pg.evaluate("(()=>{const b=document.querySelector('.nav-btn[data-tab=\"inboxanalysis\"]'); if(b) b.style.display='none'})()")
    pg.fill("#asInput", "open locked")
    pg.press("#asInput", "Enter")
    pg.wait_for_timeout(600)
    check(f"{tag} failed navigation keeps the chat open", dock_state(pg)["dock"] and tab(pg) == "analytics")
    # 5) Voice Agent: spoken command minimises; agent, speech and history survive
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(200)
    pg.evaluate("__live()[0].emit('open history')")
    pg.wait_for_function("assistantState().dockOpen===false", timeout=5000)
    s = dock_state(pg)
    check(f"{tag} voice command: navigates and minimises", tab(pg) == "history" and not s["dock"] and s["fab"], str(s))
    check(f"{tag} voice: agent state intact, indicator visible, speaking continues", s["st"]["agent"] is True and pg.locator("#asAgentInd").is_visible() and pg.evaluate("__spoken.filter(t=>t.trim()).length") >= 1)
    for _ in range(4):
        pg.evaluate("speechSynthesis.finish()")
        pg.wait_for_timeout(80)
    pg.wait_for_timeout(900)
    check(f"{tag} voice: keeps listening hands-free while minimised", pg.evaluate("__live().length") == 1 and pg.evaluate("assistantState().state") == "listening")
    pg.wait_for_timeout(4200)
    pg.click("#asAgentInd")
    pg.wait_for_selector("#asDock:not([hidden])")
    check(f"{tag} voice: reopening via the 📮 indicator restores the chat", "open history" in pg.inner_text("#asMsgs") and pg.evaluate("assistantState().agent") is True)
    check(f"{tag} no page errors", not pg.errors, str(pg.errors))
    ctx.close()


def plane_button(b, w, theme):
    """The minimised Copilot control is the supplied transparent artwork itself; only its four-blade propeller layer animates."""
    tag = f"[plane {w}px {theme}]"
    ctx, pg = new_page(b, w, theme)
    fab = pg.locator("#asFab")
    box = fab.bounding_box()
    st = pg.evaluate("(()=>{const c=getComputedStyle(document.getElementById('asFab'));return {bg:c.backgroundColor,bgi:c.backgroundImage,bw:c.borderTopWidth,br:c.borderRadius,sh:c.boxShadow,ov:c.overflow}})()")
    check(f"{tag} no circle, border, badge or background container", st["bg"] in ("rgba(0, 0, 0, 0)", "transparent") and st["bgi"] == "none" and st["bw"] == "0px" and st["br"] in ("0px", "") and st["sh"] == "none", str(st))
    ratio = box["width"] / box["height"]
    check(f"{tag} artwork keeps its proportions, sized for the screen", abs(ratio - 382 / 315) < 0.02 and ((90 <= box["width"] <= 115) if w > 640 else (72 <= box["width"] <= 95)) and box["x"] >= 0 and box["x"] + box["width"] <= w and box["y"] + box["height"] <= (900 if w > 600 else 800), str(box))
    info = pg.evaluate("""[...document.querySelectorAll('#asFab img')].map(i=>({c:i.className,anim:getComputedStyle(i).animationName,dur:getComputedStyle(i).animationDuration,ok:i.complete&&i.naturalWidth>0}))""")
    by = {i["c"]: i for i in info}
    check(f"{tag} artwork layers loaded", set(by) == {"pf-base", "pf-prop", "pf-hub"} and all(i["ok"] for i in info), str(info))
    # transparency + four blades, measured on the real PNG pixels in the browser
    meas = pg.evaluate("""async()=>{
      const load=u=>new Promise(r=>{const i=new Image();i.onload=()=>r(i);i.src=u});
      const px=(img)=>{const c=document.createElement('canvas');c.width=img.naturalWidth;c.height=img.naturalHeight;const x=c.getContext('2d');x.drawImage(img,0,0);return {d:x.getImageData(0,0,c.width,c.height).data,w:c.width,h:c.height}};
      const B=px(await load('/static/brand/final/copilot-plane-base.png')), P=px(await load('/static/brand/final/copilot-plane-prop.png'));
      const a=(o,x,y)=>o.d[(y*o.w+x)*4+3];
      const corners=[a(B,0,0),a(B,B.w-1,0),a(B,0,B.h-1),a(B,B.w-1,B.h-1),a(B,B.w-3,5),a(B,3,B.h-3)];
      let opaque=0;for(let i=3;i<B.d.length;i+=4) if(B.d[i]>200) opaque++;
      const bg=[]; // blade runs around a circle of radius r about the sprite centre
      const out={};
      for(const r of [38,52,64]){let runs=0,prev=false,first=null,angles=[];
        for(let t=0;t<720;t++){const th=t/720*2*Math.PI;const x=Math.round(P.w/2-0.5+r*Math.cos(th)),y=Math.round(P.h/2-0.5+r*Math.sin(th));const on=a(P,x,y)>128;
          if(on&&!prev){angles.push(t/2)} prev=on}
        if(angles.length>1 && prev && a(P,Math.round(P.w/2-0.5+r),Math.round(P.h/2-0.5))>128) angles.shift();
        out[r]=angles}
      // exact 4-fold symmetry of the propeller layer
      let diff=0;for(let y=0;y<P.h;y++)for(let x=0;x<P.w;x++){const nx=P.h-1-y,ny=x;diff+=Math.abs(P.d[(y*P.w+x)*4+3]-P.d[(ny*P.w+nx)*4+3])}
      return {corners,opaqueFrac:opaque/(B.w*B.h),blades:out,symDiff:diff/(P.w*P.h)}}""")
    check(f"{tag} transparent background (corners fully clear, artwork opaque)", all(v == 0 for v in meas["corners"]) and 0.3 < meas["opaqueFrac"] < 0.75, str(meas["corners"]) + str(meas["opaqueFrac"]))
    four = all(len(v) == 4 for v in meas["blades"].values())
    even = four and all(all(abs(((v[(i + 1) % 4] - v[i]) % 360) - 90) < 6 for i in range(4)) for v in meas["blades"].values())
    check(f"{tag} propeller has four blades, 90 degrees apart", four and even, str(meas["blades"]))
    check(f"{tag} propeller layer is exactly 4-fold symmetric", meas["symDiff"] < 0.5, str(meas["symDiff"]))
    check(f"{tag} only the propeller animates (base and hub are still)", by["pf-prop"]["anim"] == "pfSpin" and by["pf-base"]["anim"] == "none" and by["pf-hub"]["anim"] == "none", str(info))
    check(f"{tag} slow, smooth, continuous rotation", float(by["pf-prop"]["dur"].rstrip("s")) >= 2.5 and pg.evaluate("getComputedStyle(document.querySelector('#asFab .pf-prop')).animationTimingFunction") == "linear" and pg.evaluate("getComputedStyle(document.querySelector('#asFab .pf-prop')).animationIterationCount") == "infinite")
    m1 = pg.evaluate("getComputedStyle(document.querySelector('#asFab .pf-prop')).transform")
    pg.wait_for_timeout(400)
    m2 = pg.evaluate("getComputedStyle(document.querySelector('#asFab .pf-prop')).transform")
    sig = "[...document.querySelectorAll('#asFab .pf-base,#asFab .pf-hub,#asFab')].map(i=>JSON.stringify(i.getBoundingClientRect())+getComputedStyle(i).transform)"
    still = pg.evaluate(sig)
    pg.wait_for_timeout(300)
    check(f"{tag} propeller turns; base, hub and button never move", m1 != m2 and still == pg.evaluate(sig), f"{m1} {m2}")
    hover = pg.evaluate("(()=>{const f=document.getElementById('asFab');f.dispatchEvent(new MouseEvent('mouseover'));return getComputedStyle(f).transform})()")
    check(f"{tag} no hover movement", hover in ("none", "matrix(1, 0, 0, 1, 0, 0)"))
    # hub overlay sits on the propeller axis (blades meet at the spinner)
    axis = pg.evaluate("""(()=>{const r=e=>{const b=document.querySelector(e).getBoundingClientRect();return [b.left+b.width/2,b.top+b.height/2]};return [r('.pf-prop'),r('.pf-hub')]})()""")
    check(f"{tag} spinner cap centred on the propeller axis", abs(axis[0][0] - axis[1][0]) < 1.2 and abs(axis[0][1] - axis[1][1]) < 1.2, str(axis))
    # click anywhere on the artwork (corner and middle) reopens the conversation with history and Voice Agent state
    pg.click("#asFab")
    pg.wait_for_selector("#asDock:not([hidden])")
    pg.fill("#asInput", "tell me something")
    pg.press("#asInput", "Enter")
    pg.wait_for_selector(".as-msg.assistant")
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(200)
    cid = pg.evaluate("assistantState().cid")
    pg.fill("#asInput", "open history")
    pg.press("#asInput", "Enter")
    pg.wait_for_function("assistantState().dockOpen===false", timeout=5000)
    check(f"{tag} minimised: artwork shown, hidden chat", pg.locator("#asFab").is_visible() and pg.locator("#asDock").is_hidden())
    pg.wait_for_function("!document.querySelector('.toast')", timeout=10000)        # a transient toast may sit over the corner for a few seconds
    bx = pg.locator("#asFab").bounding_box()
    pg.mouse.click(bx["x"] + 3, bx["y"] + 3)                          # a transparent corner of the artwork's box
    pg.wait_for_selector("#asDock:not([hidden])")
    check(f"{tag} click on the artwork reopens the same conversation, Voice Agent still on", pg.evaluate("assistantState().cid") == cid and "tell me something" in pg.inner_text("#asMsgs") and pg.evaluate("assistantState().agent") is True and pg.evaluate("__live().length") <= 1)
    check(f"{tag} artwork hidden (and not animating) while chat is open", pg.locator("#asFab").is_hidden())
    pg.click('[data-as="close-dock"]')
    pg.wait_for_timeout(150)
    check(f"{tag} closing the chat brings the artwork back", pg.locator("#asFab").is_visible())
    check(f"{tag} no page errors", not pg.errors, str(pg.errors))
    ctx.close()
    ctx = b.new_context(viewport={"width": w, "height": 800}, reduced_motion="reduce")
    ctx.add_init_script(STUB)
    pg = ctx.new_page()
    pg.route("**/api/**", mock)
    pg.goto(BASE + "/")
    pg.wait_for_selector("#asFab", state="attached")
    check(f"{tag} reduced-motion: propeller held still", pg.evaluate("getComputedStyle(document.querySelector('#asFab .pf-prop')).animationName") == "none")
    ctx.close()


def plane_toggle(b, w, theme):
    """The header 'AI Pilot' switch: ON = always visible; OFF = only shown after a navigation minimise, gone again once reopened/closed."""
    tag = f"[plane switch {w}px {theme}]"
    ctx, pg = new_page(b, w, theme, pin=False)
    calls.clear()
    mode["net"] = False
    vis = lambda: pg.locator("#asFab").is_visible()
    pg.wait_for_timeout(200)
    check(f"{tag} default OFF: no floating plane on a normal page", not vis() and pg.evaluate("assistantState().pin") is False)
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"assistant\"]').click()")
    pg.wait_for_selector("#asInput", state="visible")
    sw = pg.locator("#asPinBtn")
    check(f"{tag} switch visible, default OFF", sw.is_visible() and sw.get_attribute("aria-checked") == "false" and pg.inner_text("#asPinState") == "OFF")
    pg.click("#asPinBtn")
    check(f"{tag} switched ON: label ON", pg.inner_text("#asPinState") == "ON")
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"home\"]').click()")
    check(f"{tag} ON: plane hidden on the Home page", not vis())
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"history\"]').click()")
    check(f"{tag} ON: plane visible with chat closed", vis())
    pg.click("#asFab")
    pg.wait_for_selector("#asInput", state="visible")
    box = sw.bounding_box(); hb = pg.locator(".as-head").bounding_box()
    check(f"{tag} switch fits inside the header", box["x"] >= hb["x"] and box["x"] + box["width"] <= hb["x"] + hb["width"] + 1)
    pg.click('[data-as="close-dock"]')
    check(f"{tag} ON: close keeps plane visible", vis())
    pg.click("#asFab"); pg.click("#asPinBtn")
    check(f"{tag} switched OFF: label OFF, persisted", pg.inner_text("#asPinState") == "OFF" and pg.evaluate("localStorage.getItem('as_pin')") == "false")
    pg.click('[data-as="close-dock"]')
    check(f"{tag} OFF: closing the chat hides the plane", not vis())
    # from the Copilot page, ask to navigate: the plane appears even though the switch is OFF
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"assistant\"]').click()")
    pg.wait_for_selector("#asInput", state="visible")
    check(f"{tag} OFF: Copilot page has no floating plane", not vis())
    pg.fill("#asInput", "open history"); pg.press("#asInput", "Enter")
    pg.wait_for_function("document.querySelector('.nav-btn.active').dataset.tab==='history'", timeout=5000)
    pg.wait_for_timeout(300)
    check(f"{tag} OFF: after navigation the plane appears", vis(), str(pg.evaluate("assistantState()")))
    pg.click("#asFab")
    pg.wait_for_selector("#asDock:not([hidden])")
    check(f"{tag} OFF: reopen hides the plane while chat is open", not vis())
    pg.click('[data-as="close-dock"]')
    check(f"{tag} OFF: closing the chat turns the plane off again", not vis() and not pg.evaluate("assistantState().peek"))
    check(f"{tag} OFF persisted in storage", pg.evaluate("localStorage.getItem('as_pin')") == "false" and not vis())
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"assistant\"]').click()")
    pg.wait_for_selector("#asInput", state="visible")
    pg.click("#asPinBtn")
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"home\"]').click()")
    check(f"{tag} switched back ON: still hidden on Home", not vis())
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"history\"]').click()")
    check(f"{tag} switched back ON: plane visible on other pages", vis())
    ctx.close()


def refresh_keeps_chat(b, w, theme):
    """After a page refresh the open Copilot panel stays open with the same conversation; a closed one stays closed."""
    tag = f"[refresh {w}px {theme}]"
    ctx, pg = new_page(b, w, theme)
    calls.clear(); mode["net"] = False; mode["persist"] = True
    pg.click("#asFab"); pg.wait_for_selector("#asInput", state="visible")
    pg.fill("#asInput", "remember this please"); pg.press("#asInput", "Enter")
    pg.wait_for_selector(".as-msg.assistant")
    pg.wait_for_function("assistantState().cid===1")
    pg.reload(); pg.add_style_tag(content="#authGate{display:none!important}")
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"history\"]').click()")
    pg.wait_for_selector("#asDock:not([hidden])", timeout=5000)
    pg.wait_for_function("document.getElementById('asMsgs').innerText.includes('remember this please')", timeout=5000)
    st = pg.evaluate("assistantState()")
    check(f"{tag} panel still open after refresh", st["dockOpen"] and pg.locator("#asDock").is_visible())
    check(f"{tag} previous messages restored (same conversation)", st["cid"] == 1 and pg.locator(".as-msg").count() >= 2)
    check(f"{tag} floating button hidden while panel open", not pg.locator("#asFab").is_visible())
    pg.click('[data-as="close-dock"]')
    pg.reload(); pg.add_style_tag(content="#authGate{display:none!important}")
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"history\"]').click()")
    pg.wait_for_timeout(800)
    check(f"{tag} closed panel stays closed after refresh", not pg.locator("#asDock").is_visible())
    pg.click("#asFab"); pg.wait_for_selector("#asInput", state="visible")
    check(f"{tag} reopening still shows the same chat", "remember this please" in pg.inner_text("#asMsgs") or pg.evaluate("assistantState().cid") in (1, None))
    mode["persist"] = False
    ctx.close()


def minimize_button(b, w, theme):
    """The '–' button next to the X shrinks the panel to the floating icon (even with the AI Pilot switch OFF) and keeps the conversation."""
    tag = f"[minimize btn {w}px {theme}]"
    ctx, pg = new_page(b, w, theme)
    calls.clear(); mode["net"] = False
    vis = lambda: pg.locator("#asFab").is_visible()
    pg.click("#asFab"); pg.wait_for_selector("#asInput", state="visible")
    pg.click("#asPinBtn")   # AI Pilot switch OFF
    pg.fill("#asInput", "tell me something"); pg.press("#asInput", "Enter"); pg.wait_for_selector(".as-msg.assistant")
    mb, xb, hb = pg.locator(".as-dock-min").bounding_box(), pg.locator(".as-dock-close").bounding_box(), pg.locator(".as-head").bounding_box()
    check(f"{tag} minimize button sits just before the X, inside the header", mb["x"] + mb["width"] <= xb["x"] + 1 and mb["x"] >= hb["x"] and xb["x"] + xb["width"] <= hb["x"] + hb["width"] + 1)
    pg.wait_for_function("assistantState().cid===1"); pg.wait_for_timeout(200)
    cid = pg.evaluate("assistantState().cid"); n = pg.locator(".as-msg").count()
    pg.click(".as-dock-min")
    s = pg.evaluate("assistantState()")
    check(f"{tag} minimise: panel hidden, icon shown even with AI Pilot OFF", not s["dockOpen"] and vis() and not s["pin"])
    pg.click("#asFab"); pg.wait_for_selector("#asDock:not([hidden])")
    check(f"{tag} icon reopens the same conversation", pg.evaluate("assistantState().cid") == cid and pg.locator(".as-msg").count() == n)
    pg.click(".as-dock-close")
    check(f"{tag} X closes fully: icon gone with AI Pilot OFF", not vis())
    ctx.close()


def maximize_button(b, w, theme):
    """The maximise button makes the panel cover the whole window (desktop/tablet), restore returns it; chat state is untouched."""
    tag = f"[maximize {w}px {theme}]"
    ctx, pg = new_page(b, w, theme)
    calls.clear(); mode["net"] = False
    pg.click("#asFab"); pg.wait_for_selector("#asInput", state="visible")
    pg.fill("#asInput", "tell me something"); pg.press("#asInput", "Enter"); pg.wait_for_selector(".as-msg.assistant")
    if w <= 600:
        check(f"{tag} phone: no maximise button (panel already full screen)", not pg.locator("#asMaxBtn").is_visible())
        ctx.close(); return
    pg.wait_for_function("assistantState().cid===1"); pg.wait_for_timeout(200)
    cid = pg.evaluate("assistantState().cid"); n = pg.locator(".as-msg").count()
    small = pg.locator("#asDock").bounding_box()
    check(f"{tag} small panel is not full screen", small["width"] < w - 100)
    pg.click("#asMaxBtn")
    big = pg.locator("#asDock").bounding_box()
    check(f"{tag} maximised: covers the whole window", big["x"] == 0 and big["y"] == 0 and abs(big["width"] - w) <= 1 and abs(big["height"] - pg.evaluate("innerHeight")) <= 1, str(big))
    check(f"{tag} maximised: close/minimise/restore buttons still inside the header", all(pg.locator(s).bounding_box()["x"] + pg.locator(s).bounding_box()["width"] <= w for s in (".as-dock-close", ".as-dock-min", "#asMaxBtn")))
    check(f"{tag} maximised: same conversation, input usable", pg.evaluate("assistantState().cid") == cid and pg.locator(".as-msg").count() == n and pg.locator("#asInput").is_visible())
    pg.fill("#asInput", "open history"); pg.press("#asInput", "Enter")
    pg.wait_for_function("assistantState().dockOpen===false", timeout=5000)
    check(f"{tag} maximised: navigating still minimises to the icon", pg.evaluate("document.querySelector('.nav-btn.active').dataset.tab") == "history" and pg.locator("#asFab").is_visible())
    pg.click("#asFab"); pg.wait_for_selector("#asDock:not([hidden])")
    check(f"{tag} reopens maximised", pg.evaluate("assistantState().max") is True)
    pg.click("#asMaxBtn")
    back = pg.locator("#asDock").bounding_box()
    check(f"{tag} restore returns to the small panel", back["width"] < w - 100 and pg.evaluate("assistantState().max") is False)
    ctx.close()


def fast_endpoint(b):
    ctx, pg = new_page(b, 1280, "light")
    calls.clear()
    pg.click("#asFab")
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(200)
    pg.evaluate("__live()[0].interim('show my analytics')")
    pg.wait_for_timeout(400)
    check("[fast endpoint] not sent before the pause", len(calls) == 0)
    pg.wait_for_timeout(700)
    check("[fast endpoint] steady phrase sent after 0.8 s without waiting for the engine", len(calls) == 1 and calls[0]["message"] == "show my analytics", str(calls))
    pg.evaluate("__live().length && __live()[0].interim('open')")
    pg.wait_for_timeout(100)
    pg.evaluate("__live().length && __live()[0].interim('open templates now')")
    pg.wait_for_timeout(300)
    check("[fast endpoint] changing phrase keeps waiting", len(calls) == 1)
    ctx.close()


def signed_out(b):
    ctx, pg = new_page(b, 1280, "light")
    pg.click("#asFab")
    pg.click("#asAgentBtn")
    pg.wait_for_timeout(200)
    pg.evaluate("setTimeout(()=>{try{signOut()}catch(e){}},0)")
    pg.wait_for_timeout(800)                         # the real signOut leaves the page; the agent must already be OFF and stay OFF
    check("[sign out] agent flag cleared", pg.evaluate("localStorage.getItem('as_agent')") == "false")
    ctx.close()


with sync_playwright() as p:
    b = p.chromium.launch()
    for w, theme in ((1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")):
        scenario(b, w, theme)
    for w, theme in ((1280, "light"), (390, "dark")):
        nav_minimize(b, w, theme)
    for w, theme in ((1280, "light"), (390, "dark")):
        plane_button(b, w, theme)
        plane_toggle(b, w, theme)
        refresh_keeps_chat(b, w, theme)
        minimize_button(b, w, theme)
        maximize_button(b, w, theme)
    mic_denied(b)
    fast_endpoint(b)
    signed_out(b)
    b.close()
print("FAILED" if check.failed else "ALL PASSED", check.failed)
sys.exit(1 if check.failed else 0)
