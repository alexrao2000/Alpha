"""Replay populated evaluation workspaces and their responsive relationships."""
import argparse
import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--url', default='http://127.0.0.1:8767/')
parser.add_argument('--template', type=Path)
parser.add_argument('--browser-executable')
parser.add_argument('--screenshots', type=Path)
parser.add_argument('--report', type=Path)
args = parser.parse_args()
if args.screenshots:
    args.screenshots.mkdir(parents=True, exist_ok=True)


def navigate(page, name):
    page.get_by_role('button', name=name, exact=True).click()
    expect(page.get_by_role('button', name=name, exact=True)).to_have_attribute('aria-current', 'page')


def verify_view(page, name, pair, width):
    """Verify meaningful adjacent surfaces, usable native controls, and actual overflow."""
    page.evaluate('window.scrollTo(0,0)')
    geometry = page.evaluate('''(pair) => {
        const bounds = pair.map(selector => {
            const el = document.querySelector(selector), r = el.getBoundingClientRect();
            return {left:r.left, right:r.right, top:r.top, bottom:r.bottom, width:r.width};
        });
        const selects = [...document.querySelectorAll('.ds-select')].filter(e=>e.getClientRects().length).map(e=>{
            const a=e.querySelector('select').getBoundingClientRect(), b=e.querySelector('.ds-chevron').getBoundingClientRect();
            return {delta:Math.abs(a.top+a.height/2-b.top-b.height/2), inset:a.right-b.right};
        });
        return {bounds, selects, overflow:Math.max(0,document.documentElement.scrollWidth-innerWidth)};
    }''', pair)
    tooltip_checks = []
    for button in page.locator('button.ds-icon-button:visible:enabled').all():
        label = button.get_attribute('aria-label')
        assert label, name
        button.hover()
        expect(button.locator('.ds-tooltip')).to_be_visible()
        page.mouse.move(0, 0)
        button.focus()
        expect(button.locator('.ds-tooltip')).to_be_visible()
        tooltip_checks.append({'label': label, 'named': True, 'hover': True, 'focus': True})
    geometry['iconTooltips'] = tooltip_checks
    page.evaluate('window.scrollTo(0,0)')
    assert geometry['overflow'] == 0, (name, geometry)
    assert all(row['delta'] <= 1 and row['inset'] > 0 for row in geometry['selects']), (name, geometry)
    a, b = geometry['bounds']
    assert all(bound['width'] > 0 for bound in (a, b)), (name, geometry)
    if width >= 1200:
        assert a['right'] <= b['left'] + 1 or b['right'] <= a['left'] + 1, (name, geometry)
        assert max(a['top'], b['top']) < page.viewport_size['height'], (name, geometry)
    if args.screenshots:
        page.mouse.move(0, 0)
        page.evaluate('document.activeElement?.blur()')
        page.screenshot(path=str(args.screenshots / f'{name.lower().replace(" ", "-")}-{width}.png'), animations='disabled')
    return geometry


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=args.browser_executable, headless=True, args=['--no-sandbox'])
    page = browser.new_page(viewport={'width': 1280, 'height': 900}, reduced_motion='reduce')
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    if args.template:
        template = args.template.read_text(encoding='utf-8')
        def override(route):
            response = route.fetch()
            token = re.search(r'<meta name="alpha-token" content="([^"]+)"', response.text())
            assert token
            route.fulfill(response=response, body=template.replace('__ALPHA_TOKEN__', token.group(1)))
        page.route(args.url, override)
    page.goto(args.url)
    expect(page.locator('#status')).to_have_text('Ready', timeout=20000)
    navigate(page, 'Data')
    page.get_by_role('button', name='Load Synthetic Demo', exact=True).click()
    expect(page.locator('#inventory h3')).to_be_visible(timeout=20000)
    expect(page.locator('#status')).to_have_text('Ready', timeout=20000)
    page.locator('#observationList button').first.click()
    expect(page.locator('#observationDetail')).to_contain_text('"id"')
    report = {'surfaces': {}, 'passed': False}
    pairs = {'Data': ['.import-panel', '.snapshot-workspace'], 'Methodologies': ['.build-editor', '.run-controls'], 'Runs': ['.results-panel', '.result-evidence'], 'Improve Tests': ['.improvement-inputs', '.cycle-workspace']}
    report['surfaces']['Data'] = {'desktop': verify_view(page, 'Data', pairs['Data'], 1280)}
    navigate(page, 'Methodologies')
    page.get_by_role('button', name='New Methodology').click()
    page.locator('#planTitle').fill('Fixture Replay')
    page.get_by_role('button', name='Add Check', exact=True).click()
    remove = page.get_by_role('button', name='Remove Check').last
    remove.hover()
    expect(remove.locator('.ds-tooltip')).to_be_visible()
    remove.focus()
    expect(remove.locator('.ds-tooltip')).to_be_visible()
    remove.click()
    expect(page.locator('#rules .rule')).to_have_count(1)
    report['surfaces']['Methodologies'] = {'desktop': verify_view(page, 'Methodologies', pairs['Methodologies'], 1280)}
    page.get_by_role('button', name='Run Methodology', exact=True).click()
    expect(page.locator('#results tbody tr, #results tr').first).to_be_visible(timeout=20000)
    expect(page.locator('#resultTitle')).to_have_text('Fixture Replay')
    expect(page.locator('#status')).to_have_text('Ready', timeout=20000)
    statuses = page.locator('#results .verdict').all_text_contents()
    assert statuses
    page.locator('#filter').select_option(statuses[0].lower())
    assert all(status == statuses[0] for status in page.locator('#results .verdict').all_text_contents())
    page.locator('#filter').select_option('')
    page.locator('#results tr button').first.click()
    expect(page.locator('#reviewEvidence')).to_contain_text('"observation"')
    navigate(page, 'Methodologies')
    page.get_by_role('button', name='Run Methodology', exact=True).click()
    expect(page.get_by_role('button', name='Runs', exact=True)).to_have_attribute('aria-current','page',timeout=20000)
    expect(page.locator('#status')).to_have_text('Ready', timeout=20000)
    expect(page.locator('#compare option').nth(1)).to_be_attached(timeout=20000)
    page.locator('#compare').select_option(index=1)
    expect(page.locator('#comparison')).to_be_visible()
    page.locator('#filter').select_option(statuses[0].lower())
    expect(page.locator('#comparison')).to_be_visible()
    page.locator('#results tr button').first.click()
    expect(page.locator('#reviewEvidence')).to_contain_text('"observation"')
    report['surfaces']['Runs'] = {'desktop': verify_view(page, 'Runs', pairs['Runs'], 1280)}
    navigate(page, 'Improve Tests')
    page.get_by_role('button', name='Load Labeled Demo').click()
    expect(page.locator('#metaDiscoveryCount')).not_to_have_text('0 Labels', timeout=20000)
    expect(page.locator('#metaHoldoutCount')).not_to_have_text('0 Labels')
    expect(page.locator('#status')).to_have_text('Ready', timeout=20000)
    page.locator('#metaAttest').check()
    page.get_by_role('button', name='Freeze Candidate').click()
    expect(page.locator('#metaResultTitle')).not_to_have_text('No Candidate Yet', timeout=30000)
    expect(page.locator('#metaComparison')).to_be_visible()
    expect(page.locator('#status')).to_have_text('Ready', timeout=20000)
    if page.locator('#metaValidate').is_enabled():
        page.locator('#metaValidate').click()
        expect(page.locator('#metaResultStatus')).not_to_contain_text('Frozen', timeout=30000)
    report['surfaces']['Improve Tests'] = {'desktop': verify_view(page, 'Improve Tests', pairs['Improve Tests'], 1280)}
    page.set_viewport_size({'width': 390, 'height': 844})
    for name, pair in pairs.items():
        navigate(page, name)
        report['surfaces'][name]['phone'] = verify_view(page, name, pair, 390)
    assert not errors, errors
    report['passed'] = True
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + '\n')
    browser.close()
    print('Populated data, methodology editor, filtered/compared results, and frozen improvement workflow verified.')
