from playwright.sync_api import sync_playwright, expect
from pathlib import Path
import argparse
import json
import re

parser = argparse.ArgumentParser(description="Check the harness circuit against a fresh source-only workbench.")
parser.add_argument("--url", default="http://127.0.0.1:8767/")
parser.add_argument("--browser-executable", help="Use a specific Chromium executable rather than Playwright's.")
parser.add_argument("--screenshots", type=Path, help="Optional directory for UI screenshots.")
parser.add_argument("--template", type=Path, help="Replay a candidate HTML template against the same source-only fixture backend.")
parser.add_argument("--report", type=Path, help="Write machine-readable browser measurements.")
args = parser.parse_args()
if args.screenshots:
    args.screenshots.mkdir(parents=True, exist_ok=True)
def chevrons(page):
    rows = page.locator(".ds-select:visible").evaluate_all("""nodes=>nodes.map(el=>{
        const a=el.querySelector('select').getBoundingClientRect(),b=el.querySelector('.ds-chevron').getBoundingClientRect();
        return {id:el.querySelector('select').id,delta:Math.abs(a.top+a.height/2-b.top-b.height/2),inset:a.right-b.right};
    })""")
    assert rows and all(row["delta"] <= 1 and row["inset"] > 0 for row in rows), rows
    return rows

report = {"cases": [], "chevrons": []}
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=args.browser_executable,headless=True,args=["--no-sandbox"])
    page=browser.new_page(viewport={"width":1440,"height":1080},reduced_motion="reduce",color_scheme="light")
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    if args.template:
        template = args.template.read_text(encoding="utf-8")
        def override(route):
            response = route.fetch()
            token = re.search(r'<meta name="alpha-token" content="([^"]+)"', response.text())
            assert token and "__ALPHA_TOKEN__" in template, "Missing workbench token placeholder."
            route.fulfill(response=response, body=template.replace("__ALPHA_TOKEN__", token.group(1)))
        page.route(args.url, override)
    page.goto(args.url)
    expect(page.locator("#status")).to_have_text("Ready",timeout=20000)
    page.get_by_role("button",name="Harness",exact=True).click()
    expect(page.locator("#harnessRecipe input")).to_have_count(5,timeout=20000)
    page.locator("#harnessAdapter").select_option("support")
    expect(page.locator("#harnessRecipe input")).to_have_count(5)
    expect(page.locator("#harnessRecipe input:checked")).to_have_count(4)
    expect(page.get_by_label("Ablate resolver")).to_be_disabled()
    report["chevrons"].extend(chevrons(page))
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
    report["cases"].append("fixed component, native keyboard selection and select-all")
    page.locator("#harnessLimit").fill("5")
    page.locator("#harnessTrusted").check()
    page.locator("#harnessRun").click()
    expect(page.locator("#harnessResults tbody tr")).to_have_count(5,timeout=30000)
    assert not page.locator("#harnessSettings").evaluate("e=>e.open")
    page.locator("#harnessSettings summary").click()
    expect(page.locator("#harnessLimit")).to_be_visible()
    page.locator("#harnessSettings summary").click()
    report["cases"].append("scripted ablation and reversible settings disclosure")
    expect(page.get_by_role("button",name="Inspect Remove reviewer result")).to_contain_text("-40.0 pp")
    page.get_by_role("button",name="Inspect Remove reviewer result").click()
    expect(page.locator("#harnessDetail .evidence-stat").filter(has_text="Regressions").locator("strong")).to_have_text("2")
    expect(page.locator("#harnessResults tbody tr[data-selected=true]")).to_contain_text("Remove reviewer")
    expect(page.locator('.circuit-cell.is-inspected')).to_have_attribute("data-role", "reviewer")
    page.locator("#harnessResults tbody tr").filter(has_text="Remove researcher").locator("button").click()
    expect(page.locator('.circuit-cell.is-inspected')).to_have_attribute("data-role", "researcher")
    expect(page.locator("#harnessDetail h3")).to_have_text("Remove researcher")
    expect(page.locator("#harnessDetail tbody tr")).to_have_count(5)
    report["cases"].append("bidirectional circuit and result selection with exact paired-case evidence")
    page.evaluate("window.scrollTo(0,0)")
    report["desktop"] = page.evaluate("""() => {
        const circuit=document.querySelector('.circuit-board').getBoundingClientRect(),detail=document.querySelector('#harnessDetail').getBoundingClientRect();
        const visible=selector=>{const r=document.querySelector(selector)?.getBoundingClientRect();return !!r&&r.top>=0&&r.bottom<=innerHeight&&r.left>=0&&r.right<=innerWidth;};
        return {width:innerWidth,height:innerHeight,pageHeight:document.documentElement.scrollHeight,overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth),
            circuitAndEvidenceVisible:circuit.top>=0&&detail.bottom<=innerHeight,
            comparisonCoVisible:visible('.circuit-board')&&visible('#harnessResults tbody tr[data-selected=true]')&&visible('#harnessDetail h3')&&visible('#harnessDetail .evidence-stats')};
    }""")
    report["chevrons"].extend(chevrons(page))
    if args.screenshots:
        page.screenshot(path=str(args.screenshots/"Alpha-circuit-desktop.png"),animations="disabled")
    # Verify separate variant selection and evidence restore.
    for caption, target in (("Data", "#dataView"), ("Methodologies", "#buildView"),
                            ("Runs", "#resultsView"), ("Improve tests", "#improveView")):
        page.get_by_role("button",name=caption,exact=True).click()
        expect(page.locator(target)).to_be_visible()
    page.get_by_role("button",name="Harness",exact=True).click()
    expect(page.get_by_label("Ablate planner")).to_be_checked()
    page.set_viewport_size({"width":390,"height":844})
    page.evaluate("window.scrollTo(0,0)")
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    assert page.locator("nav button[aria-current=page]").evaluate("""e => {
        const tab=e.getBoundingClientRect(), nav=e.parentElement.getBoundingClientRect();
        return tab.left>=nav.left-1 && tab.right<=nav.right+1;
    }""")
    horizontal = page.locator(".circuit-scroll").evaluate("e=>e.scrollWidth>e.clientWidth")
    report["chevrons"].extend(chevrons(page))
    report["phone"] = page.evaluate("() => ({width:innerWidth,height:innerHeight,overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth),pageHeight:document.documentElement.scrollHeight})")
    last_component = page.locator("#harnessRecipe input").last
    last_component.focus()
    expect(last_component).to_be_focused()
    expect(last_component).to_be_in_viewport()
    if horizontal:
        assert page.locator(".circuit-scroll").evaluate("e=>e.scrollLeft>0")
        page.locator(".circuit-scroll").evaluate("e=>e.scrollLeft=0")
    page.evaluate("window.scrollTo(0,0)")
    if args.screenshots:
        page.screenshot(path=str(args.screenshots/"Alpha-circuit-mobile.png"),animations="disabled")
    page.reload()
    expect(page.locator("#harnessView")).to_be_visible(timeout=20000)
    expect(page.locator("#harnessResults tbody tr")).to_have_count(5,timeout=20000)
    expect(page.locator("#harnessHistory")).not_to_have_value("")
    expect(page.locator("#status")).to_have_text("Ready",timeout=20000)
    page.get_by_role("button",name="Inspect Remove reviewer result").click()
    expect(page.locator("#harnessDetail .evidence-stat").filter(has_text="Regressions").locator("strong")).to_have_text("2")
    assert not errors,errors
    report["cases"].append("view switching, phone circuit overflow, centered dropdowns and reload restoration")
    report["passed"] = True
    if args.report:
        args.report.write_text(json.dumps(report,indent=2)+"\n")
    page.set_viewport_size({"width":1440,"height":1080})
    page.emulate_media(color_scheme="dark",reduced_motion="reduce")
    page.evaluate("window.scrollTo(0,0)")
    if args.screenshots:
        page.screenshot(path=str(args.screenshots/"Alpha-circuit-dark.png"),full_page=True,animations="disabled")
    print("Circuit selections, keyboard, row drill-down, saved results, view switching, light/dark and mobile verified.")
    browser.close()
