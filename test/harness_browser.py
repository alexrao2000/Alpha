from playwright.sync_api import sync_playwright, expect
from pathlib import Path
import argparse

parser = argparse.ArgumentParser(description="Check the harness circuit against a fresh source-only workbench.")
parser.add_argument("--url", default="http://127.0.0.1:8767/")
parser.add_argument("--browser-executable", help="Use a specific Chromium executable rather than Playwright's.")
parser.add_argument("--screenshots", type=Path, help="Optional directory for UI screenshots.")
args = parser.parse_args()
if args.screenshots:
    args.screenshots.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=args.browser_executable,headless=True,args=["--no-sandbox"])
    page=browser.new_page(viewport={"width":1440,"height":980},reduced_motion="reduce",color_scheme="light")
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.goto(args.url)
    expect(page.locator("#status")).to_have_text("Ready",timeout=20000)
    page.get_by_role("button",name="Harness",exact=True).click()
    expect(page.locator("#harnessRecipe input")).to_have_count(5,timeout=20000)
    page.locator("#harnessAdapter").select_option("support")
    expect(page.locator("#harnessRecipe input")).to_have_count(5)
    expect(page.locator("#harnessRecipe input:checked")).to_have_count(4)
    expect(page.get_by_label("Ablate resolver")).to_be_disabled()
    # Keyboard and pointer controls update the variant count and keep the fixed role.
    page.get_by_label("Ablate planner").focus()
    page.keyboard.press("Space")
    expect(page.locator("#harnessRecipe input:checked")).to_have_count(3)
    expect(page.get_by_label("Ablate planner")).not_to_be_checked()
    page.locator("#harnessSelectAll").click()
    expect(page.locator("#harnessRecipe input:checked")).to_have_count(4)
    page.locator("#harnessSelectAll").click()
    expect(page.locator("#harnessRecipe input:checked")).to_have_count(0)
    expect(page.locator("#harnessRun")).to_be_disabled()
    page.locator("#harnessSelectAll").click()
    expect(page.locator("#harnessRecipe input:checked")).to_have_count(4)
    page.locator("#harnessLimit").fill("5")
    page.locator("#harnessTrusted").check()
    page.locator("#harnessRun").click()
    expect(page.locator("#harnessResults tbody tr")).to_have_count(5,timeout=30000)
    expect(page.get_by_role("button",name="Inspect Remove reviewer result")).to_contain_text("-40.0 pp")
    page.get_by_role("button",name="Inspect Remove reviewer result").click()
    expect(page.locator("#harnessDetail")).to_contain_text("Regressions: 2")
    expect(page.locator("#harnessResults tbody tr[data-selected=true]")).to_contain_text("Remove reviewer")
    page.evaluate("window.scrollTo(0,0)")
    if args.screenshots:
        page.screenshot(path=str(args.screenshots/"Alpha-circuit-desktop.png"),full_page=True,animations="disabled")
    # Verify separate variant selection and evidence restore.
    page.get_by_role("button",name="Data",exact=True).click()
    expect(page.locator("#dataView")).to_be_visible()
    page.get_by_role("button",name="Harness",exact=True).click()
    expect(page.get_by_label("Ablate planner")).to_be_checked()
    page.set_viewport_size({"width":390,"height":844})
    page.evaluate("window.scrollTo(0,0)")
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    assert page.locator("nav button[aria-current=page]").evaluate("""e => {
        const tab=e.getBoundingClientRect(), nav=e.parentElement.getBoundingClientRect();
        return tab.left>=nav.left-1 && tab.right<=nav.right+1;
    }""")
    assert page.locator(".circuit-scroll").evaluate("e=>e.scrollWidth>e.clientWidth")
    page.locator("#harnessRecipe input").last.focus()
    expect(page.locator(".circuit-scroll")).to_be_visible()
    assert page.locator(".circuit-scroll").evaluate("e=>e.scrollLeft>0")
    page.locator(".circuit-scroll").evaluate("e=>e.scrollLeft=0")
    page.evaluate("window.scrollTo(0,0)")
    if args.screenshots:
        page.screenshot(path=str(args.screenshots/"Alpha-circuit-mobile.png"),full_page=True,animations="disabled")
    page.reload()
    expect(page.locator("#harnessView")).to_be_visible(timeout=20000)
    expect(page.locator("#harnessResults tbody tr")).to_have_count(5,timeout=20000)
    expect(page.locator("#harnessHistory")).not_to_have_value("")
    expect(page.locator("#status")).to_have_text("Ready",timeout=20000)
    page.get_by_role("button",name="Inspect Remove reviewer result").click()
    expect(page.locator("#harnessDetail")).to_contain_text("Regressions: 2")
    assert not errors,errors
    page.set_viewport_size({"width":1440,"height":980})
    page.emulate_media(color_scheme="dark",reduced_motion="reduce")
    page.evaluate("window.scrollTo(0,0)")
    if args.screenshots:
        page.screenshot(path=str(args.screenshots/"Alpha-circuit-dark.png"),full_page=True,animations="disabled")
    print("Circuit selections, keyboard, row drill-down, saved results, view switching, light/dark and mobile verified.")
    browser.close()
