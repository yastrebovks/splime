"""The real density select decoration loads under the unchanged product CSP."""
from .browser_test_support import chrome_options
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from spl.personal.control import CONTENT_SECURITY_POLICY
from .test_mask_canvas import mask_site


def test_select_decoration_is_a_real_same_origin_http_asset_under_product_csp(mask_site):
    origin, _ = mask_site
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, **chrome_options())
        try:
            page = browser.new_page()
            violations = []; images = []
            page.expose_function('recordCspViolation', lambda value: violations.append(value))
            page.add_init_script("addEventListener('securitypolicyviolation',event=>recordCspViolation({directive:event.effectiveDirective,uri:event.blockedURI}))")
            page.on('response', lambda response: images.append(response) if response.request.resource_type == 'image' else None)
            response = page.goto(origin + '/layout')
            assert response.headers['content-security-policy'] == CONTENT_SECURITY_POLICY
            assert "img-src 'self' blob:;" in CONTENT_SECURITY_POLICY
            select = page.get_by_role('combobox', name='Model · On this computer', exact=True)
            expect(select).to_be_visible()
            background = select.evaluate('node=>getComputedStyle(node).backgroundImage')
            assert background == 'url("' + origin + '/console/local/select-chevron.svg")'
            image = page.wait_for_function("()=>performance.getEntriesByType('resource').some(entry=>entry.name.endsWith('/select-chevron.svg'))")
            assert image.json_value() is True
            response = next(response for response in images if urlsplit(response.url).path == '/console/local/select-chevron.svg')
            assert response.status == 200 and response.headers['content-type'].startswith('image/svg+xml')
            assert b'M6 9l6 6 6-6' in response.body()
            assert not violations, violations
            for width in (1440, 375):
                page.set_viewport_size({'width': width, 'height': 1000})
                expect(select).to_be_visible()
                assert select.evaluate('node=>getComputedStyle(node).paddingInlineEnd') == '40px'
        finally:
            browser.close()
