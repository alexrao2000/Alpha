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

def circuit_bounds(page):
    return page.evaluate("""() => {
        const board=document.querySelector('.circuit-board').getBoundingClientRect();
        const settings=document.querySelector('.experiment-settings').getBoundingClientRect();
        const evidence=document.querySelector("#harnessDetail").getBoundingClientRect(), results=document.querySelector("#harnessResultsPanel").getBoundingClientRect();
        const primary={boardHeight:board.height,boardWidth:board.width,boardTop:board.top+scrollY,settingsTop:settings.top+scrollY,resultsTop:results.top+scrollY};
        if(innerWidth>=1161){primary.evidenceHeight=evidence.height;primary.evidenceTop=evidence.top+scrollY;}
        return primary;
    }""")

def defer_request(page, pattern, action):
    held = []
    page.route(pattern, lambda route: held.append(route), times=1)
    with page.expect_request(pattern, timeout=20000):
        action()
    before = circuit_bounds(page)
    assert len(held) == 1, f"Expected one deferred request for {pattern}"
    held[0].continue_()
    return before

def enter_recipe(page):
    loading = defer_request(page, "**/api/harness/describe", lambda: page.get_by_role("button",name="Harness",exact=True).click())
    expect(page.locator("#harnessRecipe input")).to_have_count(5,timeout=20000)
    expect(page.locator("#harnessAdapter")).to_have_value("support")
    return loading, circuit_bounds(page)

def run_with_stability(page, before):
    page.locator("#harnessTrusted").check()
    pending = defer_request(page, "**/api/harness/run", lambda: page.locator("#harnessRun").click())
    expect(page.locator("#harnessResults tbody tr")).to_have_count(5,timeout=30000)
    after = circuit_bounds(page)
    stages={"loading":before[0],"recipe":before[1],"pending_result":pending,"result":after}
    shift=max(max(abs(values[k]-before[0][k]) for k in values) for values in stages.values())
    assert shift<=1, stages
    return {"width":page.viewport_size["width"],"max_shift_px":shift,"stages":stages}

def check_experiment_controls(page):
    settings = page.locator('#harnessSettings')
    trigger = page.locator('#harnessSettingsTrigger')
    close = page.locator('#harnessSettingsClose')
    expect(settings).to_be_hidden()
    trigger.scroll_into_view_if_needed()
    tooltip_check(trigger)
    page.mouse.move(0, 0)

    def layout():
        return page.evaluate("""() => {
            const selectors=['.circuit-board','.experiment-settings','#harnessResultsPanel','#harnessDetail',
                             '#harnessResults tbody tr[data-selected=true]'];
            const regions={};
            for(const selector of selectors){
                const element=document.querySelector(selector);
                if(!element)continue;
                const r=element.getBoundingClientRect();
                regions[selector]={left:r.left+scrollX,top:r.top+scrollY,width:r.width,height:r.height};
            }
            return {regions,scrollX,scrollY,documentHeight:document.documentElement.scrollHeight};
        }""")

    closed = layout()
    trigger.click()
    expect(trigger).to_have_attribute('aria-expanded','true')
    expect(page.locator('#harnessLimit')).to_be_visible()
    popup = settings.bounding_box()
    assert popup['x'] >= 0 and popup['y'] >= 0, popup
    viewport = page.viewport_size
    assert popup['x'] + popup['width'] <= viewport['width'] + 1 and popup['y'] + popup['height'] <= viewport['height'] + 1, popup
    opened = layout()
    trials = page.locator('#harnessTrials')
    old_trials = trials.input_value()
    old_count = page.locator('#harnessCount strong').inner_text()
    trials.fill('10' if old_trials != '10' else '1')
    expect(page.locator('#harnessCount strong')).not_to_have_text(old_count)
    edited = layout()
    trials.fill(old_trials)
    expect(page.locator('#harnessCount strong')).to_have_text(old_count)
    if args.screenshots and viewport['width'] == 856:
        page.mouse.move(0, 0)
        page.screenshot(path=str(args.screenshots/'Alpha-settings-popover-agent-pane.png'),animations='disabled')
    page.locator('#harnessLimit').focus()
    page.keyboard.press('Escape')
    expect(settings).to_be_hidden()
    expect(trigger).to_have_attribute('aria-expanded','false')
    expect(trigger).to_be_focused()
    dismissed = layout()
    trigger.press('Enter')
    expect(settings).to_be_visible()
    close.click()
    expect(settings).to_be_hidden()
    closed_again = layout()
    shifts = [abs(state['regions'][selector][key] - closed['regions'][selector][key])
              for state in (opened,edited,dismissed,closed_again) for selector in closed['regions'] for key in closed['regions'][selector]]
    shifts.extend(abs(state[key]-closed[key]) for state in (opened,edited,dismissed,closed_again)
                  for key in ('scrollX','scrollY','documentHeight'))
    assert max(shifts) <= 1, (closed, opened, dismissed, closed_again)
    return {'width':viewport['width'],'height':viewport['height'],'max_shift_px':max(shifts),
            'closed':closed,'open':opened,'edited':edited,'popover':popup}


def check_pane_layout(page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("window.scrollTo(0,0)")
    result = page.evaluate("""() => {
        const selectors=['.circuit-board','.experiment-settings','#harnessResults tbody tr[data-selected=true]',
                         '#harnessDetail h3','#harnessDetail .evidence-stats'];
        return {overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth),
                documentHeight:document.documentElement.scrollHeight,
                regions:Object.fromEntries(selectors.map(selector=>{
                    const r=document.querySelector(selector).getBoundingClientRect();
                    return [selector,{top:r.top,bottom:r.bottom,visible:r.top>=0&&r.bottom<=innerHeight}];
                }))};
    }""")
    assert result["overflow"] == 0, result
    for selector in ('.circuit-board', '.experiment-settings', '#harnessDetail h3', '#harnessDetail .evidence-stats'):
        assert result["regions"][selector]["visible"], (width, height, result)
    if width == 856:
        assert result["regions"]['#harnessResults tbody tr[data-selected=true]']["visible"], result
    if width == 600:
        component = page.locator('#harnessRecipe input').last
        component.focus()
        expect(component).to_be_in_viewport()
        assert page.locator('.circuit-scroll').evaluate('e=>e.scrollLeft>0')
        page.locator('.circuit-scroll').evaluate('e=>e.scrollLeft=0')
        page.evaluate('window.scrollTo(0,0)')
    expect(page.locator('#harnessDetail h3')).to_have_text('Remove Researcher')
    return {"width":width,"height":height,**result}


def check_impact_tooltip(page):
    control = page.get_by_role('button', name='Inspect Remove planner result')
    tooltip = control.locator('.ds-tooltip')
    control.hover()
    expect(tooltip).to_be_visible()
    expect(tooltip).to_contain_text('Quality Change: 0 pp')
    assert tooltip.bounding_box()['y'] + tooltip.bounding_box()['height'] <= control.bounding_box()['y'] + 1
    assert tooltip.bounding_box()['y'] + tooltip.bounding_box()['height'] <= page.locator('.experiment-settings').bounding_box()['y']
    page.mouse.move(0, 0)
    control.focus()
    expect(tooltip).to_be_visible()
    page.evaluate('document.activeElement.blur()')


def capture(page, path, full_page=False):
    page.mouse.move(0, 0)
    page.evaluate("document.activeElement?.blur()")
    page.screenshot(path=str(path), full_page=full_page, animations="disabled")

def tooltip_check(locator):
    label = locator.get_attribute("aria-label")
    assert label
    locator.hover()
    expect(locator.locator(".ds-tooltip")).to_have_text(label)
    expect(locator.locator(".ds-tooltip")).to_be_visible()
    locator.focus()
    expect(locator.locator(".ds-tooltip")).to_be_visible()

report = {"cases": [], "chevrons": [], "layout_stability": [], "experiment_geometry": [], "pane_layouts": [], "convention_checks": {}}

with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=args.browser_executable,headless=True,args=["--no-sandbox"])
    page=browser.new_page(viewport={"width":1440,"height":1080},reduced_motion="reduce",color_scheme="light")
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    def open_fixture(target):
        if args.template:
            template = args.template.read_text(encoding="utf-8")
            def override(route):
                response = route.fetch()
                token = re.search(r'<meta name="alpha-token" content="([^"]+)"', response.text())
                assert token and "__ALPHA_TOKEN__" in template, "Missing workbench token placeholder."
                route.fulfill(response=response, body=template.replace("__ALPHA_TOKEN__", token.group(1)))
            target.route(args.url, override)
        target.goto(args.url)
        expect(target.locator("#status")).to_have_text("Ready",timeout=20000)
    open_fixture(page)
    initial=enter_recipe(page)
    tooltip_check(page.locator("#harnessDiscover"))
    tooltip_check(page.locator("#harnessSelectAll"))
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
    page.locator("#harnessSettingsTrigger").click()
    page.locator("#harnessLimit").fill("5")
    page.locator("#harnessSettingsClose").click()
    report["layout_stability"].append(run_with_stability(page,initial))
    assert not page.locator("#harnessSettings").evaluate("e=>e.matches(':popover-open')")
    tooltip_check(page.locator("#harnessExport"))
    expect(page.locator("#harnessCount strong")).to_have_text("25")
    expect(page.locator("#harnessCount small")).to_have_text("Planned Runs")
    expect(page.locator("#harnessCount")).to_have_attribute("aria-label",re.compile("^25 Planned Discovery Runs"))
    page.locator("#harnessCount").focus()
    expect(page.locator("#harnessCount .ds-tooltip")).to_be_visible()
    expect(page.locator("#harnessMetrics")).to_contain_text("25 / 25")
    expect(page.get_by_role("button",name="Improve Tests",exact=True)).to_be_visible()
    report["convention_checks"]["title_case"]=True
    report["convention_checks"]["familiar_icon_actions"]=True
    page.locator("#harnessSettingsTrigger").click()
    expect(page.locator("#harnessLimit")).to_be_visible()
    page.locator("#harnessSettingsClose").click()
    report["experiment_geometry"].append(check_experiment_controls(page))
    check_impact_tooltip(page)
    report["cases"].append("scripted ablation, keyboard-accessible settings popover and invariant comparison geometry")
    expect(page.get_by_role("button",name="Inspect Remove reviewer result")).to_contain_text("-40 pp")
    page.get_by_role("button",name="Inspect Remove reviewer result").click()
    expect(page.locator("#harnessDetail .evidence-stat").filter(has_text="Regressions").locator("strong")).to_have_text("2")
    expect(page.locator("#harnessResults tbody tr[data-selected=true]")).to_contain_text("Remove Reviewer")
    expect(page.locator('.circuit-cell.is-inspected')).to_have_attribute("data-role", "reviewer")
    page.locator("#harnessResults tbody tr").filter(has_text="Remove Researcher").locator("button").click()
    expect(page.locator('.circuit-cell.is-inspected')).to_have_attribute("data-role", "researcher")
    expect(page.locator("#harnessDetail h3")).to_have_text("Remove Researcher")
    expect(page.locator("#harnessDetail tbody tr")).to_have_count(5)
    expect(page.locator("#harnessDetail thead")).to_contain_text("Discovery Case (Trial 1)")
    assert page.locator("#harnessDetail .case-name").first.evaluate("e=>e.firstChild.textContent")=="01"
    expect(page.locator("#harnessDetail .case-name").first).to_have_attribute("title","discovery-01 / Trial 1")
    expect(page.locator("#harnessResults tbody tr.is-baseline")).to_contain_text("100%")
    expect(page.locator("#harnessResults")).not_to_contain_text("100.0%")
    expect(page.locator("#harnessDetail .verdict-icon[aria-label='Pass']")).to_have_count(5)
    tooltip_check(page.locator("#harnessDetail .evidence-return"))
    report["convention_checks"]["data_formatting"]=True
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
        capture(page, args.screenshots/"Alpha-circuit-desktop.png")
    # Verify that the circuit, selected comparison and paired summary fit together
    # at a realistic laptop viewport, before any scroll or focus-induced jump.
    page.set_viewport_size({"width":1280,"height":720})
    page.evaluate("window.scrollTo(0,0)")
    laptop = page.evaluate("""() => {
        const selectors=['.circuit-board','#harnessResults tbody tr[data-selected=true]','#harnessDetail .evidence-stats'];
        return Object.fromEntries(selectors.map(selector=>{
            const r=document.querySelector(selector).getBoundingClientRect();
            return [selector,{top:r.top,bottom:r.bottom,visible:r.top>=0&&r.bottom<=innerHeight}];
        }));
    }""")
    assert all(row["visible"] for row in laptop.values()), laptop
    report["laptop_comparison"]=laptop
    if args.screenshots:
        capture(page,args.screenshots/"Alpha-circuit-laptop.png")
    for name, width, height in (("agent-pane",856,828),("shallow-pane",1024,640),("narrow-pane",600,760)):
        report["pane_layouts"].append(check_pane_layout(page,width,height))
        report["chevrons"].extend(chevrons(page))
        report["experiment_geometry"].append(check_experiment_controls(page))
        page.evaluate("window.scrollTo(0,0)")
        if args.screenshots:
            capture(page,args.screenshots/f"Alpha-circuit-{name}.png")
    report["cases"].append("docked, shallow and narrow browser panes keep circuit, execution controls and selected evidence co-visible")
    page.set_viewport_size({"width":1440,"height":1080})
    # Verify separate variant selection and evidence restore.
    for caption, target in (("Data", "#dataView"), ("Methodologies", "#buildView"),
                            ("Runs", "#resultsView"), ("Improve Tests", "#improveView")):
        page.get_by_role("button",name=caption,exact=True).click()
        expect(page.locator(target)).to_be_visible()
        if caption == "Data":
            expect(page.get_by_role("heading", name="Data Snapshots")).to_be_visible()
            tooltip_check(page.get_by_role("button", name="Refresh Snapshots"))
            tooltip_check(page.get_by_role("button", name="Download Snapshot JSON"))
        elif caption == "Methodologies":
            tooltip_check(page.get_by_role("button", name="Export Methodology JSON"))
        elif caption == "Runs":
            tooltip_check(page.get_by_role("button", name="Export Run JSON"))
        else:
            tooltip_check(page.get_by_role("button", name="Export Cycle JSON"))
    page.get_by_role("button",name="Harness",exact=True).click()
    expect(page.get_by_label("Ablate planner")).to_be_checked()
    page.set_viewport_size({"width":390,"height":844})
    page.evaluate("window.scrollTo(0,0)")
    assert not page.evaluate("document.documentElement.scrollWidth>innerWidth")
    page.wait_for_function("""() => {
        const e=document.querySelector("nav button[aria-current=page]");
        const tab=e.getBoundingClientRect(), nav=e.parentElement.getBoundingClientRect();
        return tab.left>=nav.left-1 && tab.right<=nav.right+1;
    }""", timeout=2000)
    horizontal = page.locator(".circuit-scroll").evaluate("e=>e.scrollWidth>e.clientWidth")
    report["chevrons"].extend(chevrons(page))
    report["experiment_geometry"].append(check_experiment_controls(page))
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
        capture(page, args.screenshots/"Alpha-circuit-mobile.png")
    page.reload()
    expect(page.locator("#harnessView")).to_be_visible(timeout=20000)
    expect(page.locator("#harnessResults tbody tr")).to_have_count(5,timeout=20000)
    expect(page.locator("#harnessHistory")).not_to_have_value("")
    expect(page.locator("#status")).to_have_text("Ready",timeout=20000)
    page.get_by_role("button",name="Inspect Remove reviewer result").click()
    expect(page.locator("#harnessDetail .evidence-stat").filter(has_text="Regressions").locator("strong")).to_have_text("2")
    assert not errors,errors
    phone=browser.new_page(viewport={"width":390,"height":844},reduced_motion="reduce")
    open_fixture(phone)
    phone_initial=enter_recipe(phone)
    report["layout_stability"].append(run_with_stability(phone, phone_initial))
    phone.close()
    live=browser.new_page(viewport={"width":856,"height":828},reduced_motion="reduce")
    open_fixture(live)
    enter_recipe(live)
    live.locator('#harnessAdapter').select_option('integrations/crewai-self-review/adapter.json')
    expect(live.locator('#harnessLive')).not_to_have_class('stack hidden',timeout=20000)
    expect(live.locator('#status')).to_have_text('Ready',timeout=20000)
    live.locator('#harnessSettingsTrigger').scroll_into_view_if_needed()
    base=circuit_bounds(live)
    live.locator('#harnessSettingsTrigger').click()
    expect(live.locator('#harnessModel')).to_be_visible()
    expect(live.locator('#harnessAllowLive')).not_to_be_checked()
    expect(live.locator('#harnessRun')).to_be_disabled()
    live.locator('#harnessLive summary').click()
    expect(live.locator('#harnessPrices')).to_be_visible()
    live.wait_for_function("""() => {const r=document.getElementById('harnessSettings').getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight+1}""",timeout=2000)
    assert circuit_bounds(live)==base
    live.keyboard.press('Escape')
    expect(live.locator('#harnessSettings')).to_be_hidden()
    assert circuit_bounds(live)==base
    live.close()
    report["cases"].append("nested live configuration stays contained; no model run or consent, no page movement")
    report["cases"].append("stable circuit and neighboring settings through delayed recipe and results at both widths")
    report["cases"].append("view switching, phone circuit overflow, centered dropdowns and reload restoration")
    report["passed"] = True
    if args.report:
        args.report.write_text(json.dumps(report,indent=2)+"\n")
    page.set_viewport_size({"width":1440,"height":1080})
    page.emulate_media(color_scheme="dark",reduced_motion="reduce")
    page.evaluate("window.scrollTo(0,0)")
    if args.screenshots:
        capture(page, args.screenshots/"Alpha-circuit-dark.png", full_page=True)
    print("Circuit selections, keyboard, row drill-down, saved results, view switching, light/dark and mobile verified.")
    browser.close()
