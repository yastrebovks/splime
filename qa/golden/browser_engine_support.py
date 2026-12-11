"""Strict browser error policy, shared by engine suites and composer golden."""

from urllib.parse import urlsplit


class BrowserErrors(list):
    def __init__(self, page, *, personal_signin=False):
        super().__init__()
        self.page = page
        self.loading_signin = personal_signin
        self.probe = None
        self.probe_console_consumed = False
        self.expected = []
        page.on("response", self.response)
        page.on("console", self.console)
        page.on("pageerror", lambda error: self.append("unhandled: " + str(error)))
        page.on(
            "requestfailed",
            lambda req: (
                self.append("module load failed: " + urlsplit(req.url).path) if req.resource_type == "script" else None
            ),
        )
        page.add_init_script(
            "window.__cspViolations=[];addEventListener('securitypolicyviolation',e=>window.__cspViolations.push(e.effectiveDirective));addEventListener('unhandledrejection',()=>window.__rejection=true)"
        )

    def signed_in(self):
        self.loading_signin = False

    def response(self, response):
        if response.status != 401:
            return
        parsed = urlsplit(response.url)
        # Owner exception for the cross-browser task, 2026-12-03:
        # [task](../../../qa/evidence/console-cross-browser-20261203/REPORT.md)
        # удалить при следующем релизе SDK: pre-login session probe must return
        # 200 {"signed_in": false}. No other HTTP/console failure is exempt.
        if (
            self.loading_signin
            and self.probe is None
            and response.request.method == "GET"
            and parsed.path == "/personal/v1/session"
            and not parsed.query
            and (parsed.scheme, parsed.netloc) == (urlsplit(self.page.url).scheme, urlsplit(self.page.url).netloc)
        ):
            self.probe = response.url
            self.expected.append({"method": "GET", "path": parsed.path, "status": 401, "phase": "loading sign-in"})
            return
        self.append("Unexpected HTTP 401: " + response.request.method + " " + parsed.path)

    def console(self, message):
        if message.type != "error":
            return
        location = message.location.get("url", "")
        if (
            self.probe
            and not self.probe_console_consumed
            and location == self.probe
            and message.text.startswith("Failed to load resource:")
            and "401" in message.text
        ):
            self.probe_console_consumed = True
            return
        self.append("console: " + message.text + " [" + urlsplit(location).path + "]")

    def assert_clean(self):
        assert not self, self
        assert not self.page.evaluate("window.__cspViolations||[]")
        assert not self.page.evaluate("window.__rejection||false")
