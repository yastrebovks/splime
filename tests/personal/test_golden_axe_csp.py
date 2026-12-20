"""Pinned axe parses imported CSS without violating or relaxing product CSP."""
from .browser_test_support import chrome_options
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import Error, sync_playwright

from spl.personal.control import CONTENT_SECURITY_POLICY

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / 'qa/golden'
spec = importlib.util.spec_from_file_location('axe_csp_support', GOLDEN / 'axe_csp_support.py')
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)
AXE = Path(os.environ.get('SPL_AXE_MODULE', '/private/tmp/splime-personal-ux-axe.min.js'))


@pytest.fixture
def axe_site():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path); query = parse_qs(url.query)
            broken = query.get('broken') == ['1']; imported = query.get('imported') == ['1']
            css = 'button{color:#111;background:#fff;font-size:18px}'
            if broken:
                css += 'p{color:#aaa;background:#fff;font-size:18px}@media (orientation:landscape){html{transform:rotate(90deg)}}'
            outer = 'body{color:#111;background:#fff}'
            if url.path == '/':
                extra = '<link rel="stylesheet" href="/middle.css?broken=0&second=1">' if query.get('ambiguous') == ['1'] else ''
                kind = 'text/html'; raw = ('<!doctype html><html lang="en"><title>Controlled audit</title>'
                    '<link rel="stylesheet" href="/style.css?' + url.query + '">'
                    + extra + '<main><h1>Accessibility fixture</h1><button>Save</button><p>Readable fixture text</p></main></html>').encode()
            elif url.path == '/style.css':
                kind = 'text/css'
                raw = ((('@import url("/middle.css?broken=' + ('1' if broken else '0') + '") screen;') if imported else css) + outer).encode()
            elif url.path == '/middle.css':
                kind = 'text/css'; raw = ('@import url("/imported.css?broken=' + ('1' if broken else '0') + '") screen;').encode()
            elif url.path == '/imported.css':
                kind = 'text/css'; raw = css.encode()
            elif url.path == '/favicon.ico':
                self.send_response(204); self.end_headers(); return
            else:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Security-Policy', CONTENT_SECURITY_POLICY)
            self.end_headers(); self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port)
    finally:
        server.shutdown(); server.server_close(); thread.join(2)


def browser(pw, engine):
    return (pw.chromium if engine == 'chrome' else getattr(pw, engine)).launch(headless=True,
        **(chrome_options() if engine == 'chrome' else {}))


def observe(page):
    errors = []
    page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('response', lambda response: errors.append('HTTP ' + str(response.status)) if response.status >= 400 else None)
    page.add_init_script("window.__csp=[];addEventListener('securitypolicyviolation',e=>window.__csp.push({directive:e.effectiveDirective,blocked:e.blockedURI}));")
    return errors


def outcomes(result):
    return {group: sorted((rule['id'], rule['impact'], sorted(str(node['target']) for node in rule['nodes']))
        for rule in result[group]) for group in ('passes', 'violations', 'incomplete', 'inapplicable')}


@pytest.mark.parametrize('engine', ['chrome', 'firefox', 'webkit'])
@pytest.mark.parametrize('broken', [False, True])
@pytest.mark.parametrize('audit', ['wcag', 'all'])
def test_imported_css_preserves_all_completed_rules_and_detects_orientation_and_contrast(axe_site, engine, broken, audit):
    assert AXE.is_file(), 'Use the existing pinned axe file; never download during a test.'
    with sync_playwright() as pw:
        instance = browser(pw, engine)
        try:
            observations = []
            for imported in (False, True):
                page = instance.new_page(); errors = observe(page)
                response = page.goto(axe_site + '/?imported=' + str(int(imported)) + '&broken=' + str(int(broken)))
                page.get_by_role('button', name='Save').wait_for()
                assert response.headers['content-security-policy'] == CONTENT_SECURITY_POLICY
                assert not errors and not page.evaluate('window.__csp')
                rules = {'css-orientation-lock': {'enabled': True}}
                options = {} if audit == 'all' else None
                if imported:
                    result = compat.run_axe(page, AXE, rules=rules, options=options)
                    assert options == ({} if audit == 'all' else None)
                    if audit == 'all':
                        assert 'runOnly' not in result['toolOptions']
                    else:
                        assert result['toolOptions']['runOnly'] == {'type': 'tag', 'values': ['wcag2a', 'wcag2aa', 'wcag21aa']}
                    assert page.evaluate("""()=>{
                        const pair=[...axe._splLoadedCssom].find(([text,sheets])=>text.includes('@import')&&[...sheets].some(sheet=>sheet.href.includes('/middle.css')));
                        const native=[...pair[1]][0],priority=[1,0,0];
                        const value=axe.utils.getStyleSheetFactory(document.implementation.createHTMLDocument('probe'))({data:pair[0],root:document,priority,shadowId:'controlled',isCrossOrigin:false});
                        return value.sheet===native&&value.sheet.href.includes('/middle.css')&&value.sheet.cssRules[0].media.mediaText==='screen'&&value.root===document&&value.priority===priority&&value.shadowId==='controlled'&&value.isCrossOrigin===false;
                    }""")
                else:
                    page.evaluate(AXE.read_text())
                    baseline = {'runOnly': {'type': 'tag', 'values': ['wcag2a', 'wcag2aa', 'wcag21aa']}} if options is None else dict(options)
                    baseline['rules'] = rules
                    result = page.evaluate("async options=>await axe.run(document,options)", baseline)
                assert not errors and not page.evaluate('window.__csp'), errors
                assert not result['incomplete'], result['incomplete']
                observations.append(outcomes(result))
                actual = {r['id'] for r in result['violations']}
                if broken:
                    assert {'color-contrast', 'css-orientation-lock'} <= actual
                else:
                    assert not actual
                    assert {'color-contrast', 'css-orientation-lock'} <= {r['id'] for r in result['passes']}
                page.close()
            assert observations[0] == observations[1], {'engine': engine, 'audit': audit, 'completed_outcomes': observations}
        finally:
            instance.close()


@pytest.mark.parametrize('engine', ['chrome', 'firefox', 'webkit'])
def test_adapter_keeps_native_product_inline_style_rejection(axe_site, engine):
    with sync_playwright() as pw:
        instance = browser(pw, engine)
        try:
            page = instance.new_page(); errors = observe(page)
            response = page.goto(axe_site + '/?imported=1'); page.get_by_role('button', name='Save').wait_for()
            assert response.headers['content-security-policy'] == CONTENT_SECURITY_POLICY
            compat.run_axe(page, AXE)
            assert not errors and not page.evaluate('window.__csp'), errors
            page.evaluate("()=>{const style=document.createElement('style');style.textContent='body{color:red}';document.head.append(style)}")
            page.wait_for_function('window.__csp.length>0')
            assert any(e['directive'] == 'style-src-elem' and e['blocked'] == 'inline' for e in page.evaluate('window.__csp'))
            assert errors, 'The original browser CSP error remains observable.'
            assert page.locator('body').evaluate('n=>getComputedStyle(n).color') == 'rgb(17, 17, 17)'
        finally:
            instance.close()


@pytest.mark.parametrize('mutation', ['version', 'missing', 'duplicate'])
def test_compatibility_adapter_refuses_unreviewed_version_or_factory(tmp_path, mutation):
    source = AXE.read_text()
    if mutation == 'version': source = source.replace('/*! axe v4.14.1\n', '/*! axe v4.15.0\n', 1)
    elif mutation == 'missing': source = source.replace(compat.FACTORY, '', 1)
    else: source += compat.FACTORY
    path = tmp_path / 'axe.js'; path.write_text(source)
    with pytest.raises(ValueError, match='pinned axe version'):
        compat.axe_source(path)


@pytest.mark.parametrize('unsupported', ['@import url("/extra.css");', r'@\69mport url("/extra.css");'])
def test_raw_import_transport_is_rejected_instead_of_becoming_incomplete(axe_site, unsupported):
    with sync_playwright() as pw:
        instance = browser(pw, 'chrome')
        try:
            page = instance.new_page(); page.goto(axe_site)
            page.evaluate(compat.axe_source(AXE))
            with pytest.raises(Error, match='unambiguous loaded same-origin CSSOM'):
                page.evaluate("data=>axe.utils.getStyleSheetFactory(document.implementation.createHTMLDocument('probe'))({data})", unsupported)
            assert page.evaluate('axe._splCspFailure') == 'axe CSP adapter requires an unambiguous loaded same-origin CSSOM for imports'
        finally:
            instance.close()


def test_unsupported_cssom_api_fails_whole_audit_instead_of_passing_incomplete(axe_site):
    with sync_playwright() as pw:
        instance = browser(pw, 'chrome')
        try:
            page = instance.new_page(); page.goto(axe_site + '/?imported=1')
            page.evaluate('window.CSSStyleSheet=undefined')
            with pytest.raises(Error, match='requires synchronous CSSOM parsing'):
                compat.run_axe(page, AXE, rules={'css-orientation-lock': {'enabled': True}})
        finally:
            instance.close()


def test_ambiguous_loaded_import_source_fails_the_whole_audit(axe_site):
    with sync_playwright() as pw:
        instance = browser(pw, 'chrome')
        try:
            page = instance.new_page(); page.goto(axe_site + '/?imported=1&ambiguous=1')
            with pytest.raises(Error, match='unambiguous loaded same-origin CSSOM'):
                compat.run_axe(page, AXE, rules={'css-orientation-lock': {'enabled': True}})
        finally:
            instance.close()
