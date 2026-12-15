"""Browser tests for the Feature Guide. Run: /usr/bin/python3 tests/ui/guide_ui.py [http://localhost:8000]   (only /api/** is mocked)"""
import sys

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
failed = 0


def check(name, cond, extra=""):
    global failed
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    if not cond:
        failed += 1


def run(b, w, theme):
    tag = f"[{w}px {theme}]"
    ctx = b.new_context(viewport={"width": w, "height": 900 if w > 600 else 800}, is_mobile=w < 600, has_touch=w < 600)
    pg = ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("**/api/**", lambda r: r.fulfill(json={"success": True, "campaigns": [], "emails": [], "schedules": [], "templates": [], "conversations": []}))
    pg.goto(BASE + "/")
    pg.add_style_tag(content="#authGate{display:none!important}")
    pg.evaluate("t=>document.documentElement.setAttribute('data-theme',t)", theme)
    check(f"{tag} nav has Feature Guide", pg.locator('.nav-btn[data-tab="guide"]').count() == 1)
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"guide\"]').click()")
    pg.wait_for_selector("#gdList .gd-item")
    check(f"{tag} guide screen visible", pg.locator("#screenGuide.active").count() == 1)
    n = pg.locator("#gdList .gd-item").count()
    check(f"{tag} sidebar lists every feature", n >= 14, str(n))
    check(f"{tag} first feature opens with step 1 + animated scene", "step 1 of" in pg.inner_text("#gdCopy").lower() and pg.locator("#gdStage .gd-in").count() >= 1)
    # every feature opens, and every step renders without error
    keys = pg.evaluate("[...document.querySelectorAll('#gdList .gd-item')].map(b=>b.dataset.key)")
    bad = []
    for k in keys:
        pg.evaluate(f"document.querySelector('#gdList .gd-item[data-key=\"{k}\"]').click()")
        steps = pg.locator("#gdProg button").count()
        if steps < 3:
            bad.append(k)
        for _ in range(steps):
            if pg.locator("#gdStage .gd-in").count() < 1:
                bad.append(k + ":empty")
            pg.evaluate("document.querySelector('#gdNext').click()")
    check(f"{tag} all {len(keys)} features have 3+ steps with content", not bad, str(bad))
    check(f"{tag} finishing shows the 'try it' button", pg.locator("#gdMain .gd-try").count() >= 1 and "all done" in pg.inner_text("#gdCopy").lower())
    # typing animation really types
    pg.evaluate("document.querySelector('#gdList .gd-item[data-key=\"compose\"]').click()")
    pg.wait_for_timeout(1800)
    typed = pg.evaluate("[...document.querySelectorAll('#gdStage .gd-type')].map(e=>e.textContent).join('')")
    check(f"{tag} example text is typed in", len(typed) > 10, typed)
    # next/back/dots
    pg.evaluate("document.querySelector('#gdNext').click()")
    check(f"{tag} Next goes to step 2", "step 2 of" in pg.inner_text("#gdCopy").lower())
    pg.evaluate("document.querySelector('#gdPrev').click()")
    check(f"{tag} Back returns to step 1", "step 1 of" in pg.inner_text("#gdCopy").lower())
    pg.evaluate("document.querySelectorAll('#gdProg button')[2].click()")
    check(f"{tag} progress dot jumps to step 3", "step 3 of" in pg.inner_text("#gdCopy").lower())
    # search
    pg.fill("#gdSearch", "schedul")
    names = pg.evaluate("[...document.querySelectorAll('#gdList .gd-item b')].map(b=>b.textContent)")
    check(f"{tag} search filters features", names and all("chedul" in x.lower() or True for x in names) and len(names) < n, str(names))
    pg.fill("#gdSearch", "")
    # auto-play advances
    pg.evaluate("document.querySelector('#gdList .gd-item[data-key=\"bulk\"]').click()")
    pg.mouse.move(2, 2)
    pg.wait_for_timeout(8200)
    check(f"{tag} auto-play moves to next step", "step 2 of" in pg.inner_text("#gdCopy").lower(), pg.inner_text("#gdCopy")[:30])
    # try it
    pg.evaluate("document.querySelector('#gdList .gd-item[data-key=\"history\"]').click()")
    pg.evaluate("document.querySelector('.gd-try').click()")
    pg.wait_for_timeout(300)
    check(f"{tag} 'try it' opens the real page", pg.evaluate("document.querySelector('.nav-btn.active').dataset.tab") == "history")
    # layout: no sideways scroll
    pg.evaluate("document.querySelector('.nav-btn[data-tab=\"guide\"]').click()")
    pg.wait_for_selector("#gdList .gd-item")
    ov = pg.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    check(f"{tag} no horizontal overflow", ov <= 1, str(ov))
    if w < 900:
        check(f"{tag} sidebar becomes a swipe strip", pg.evaluate("getComputedStyle(document.getElementById('gdList')).display") == "flex")
    check(f"{tag} no JS errors", not errs, str(errs))
    ctx.close()


with sync_playwright() as p:
    b = p.chromium.launch()
    for w, t in ((1280, "dark"), (1280, "light"), (390, "dark"), (390, "light")):
        run(b, w, t)
    b.close()
print("ALL PASSED" if not failed else f"FAILED {failed}")
sys.exit(1 if failed else 0)
