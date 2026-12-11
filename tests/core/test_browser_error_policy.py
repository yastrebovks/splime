"""The owner-approved pre-login exception never hides other errors."""

from types import SimpleNamespace as NS
from qa.golden.browser_engine_support import BrowserErrors


class Page:
    url = "http://127.0.0.1:1234/"

    def on(self, *args):
        pass

    def add_init_script(self, *args):
        pass


def response(path="/personal/v1/session", method="GET"):
    return NS(url="http://127.0.0.1:1234" + path, status=401, request=NS(method=method))


def test_exactly_one_prelogin_probe_is_exempt():
    e = BrowserErrors(Page(), personal_signin=True)
    e.response(response())
    e.console(
        NS(
            type="error",
            location={"url": response().url},
            text="Failed to load resource: the server responded with a status of 401 ()",
        )
    )
    assert not e and len(e.expected) == 1
    e.response(response())
    assert e


def test_other_methods_paths_and_postlogin_are_errors():
    for r in [response("/personal/v1/chats"), response(method="POST"), response("/personal/v1/session?extra=1")]:
        e = BrowserErrors(Page(), personal_signin=True)
        e.response(r)
        assert e
    e = BrowserErrors(Page(), personal_signin=True)
    e.signed_in()
    e.response(response())
    assert e


def test_console_exception_requires_the_exact_observed_request_and_only_once():
    e = BrowserErrors(Page(), personal_signin=True)
    m = NS(type="error", location={"url": response().url}, text="Failed to load resource: 401")
    e.console(m)
    assert e
    e = BrowserErrors(Page(), personal_signin=True)
    e.response(response())
    e.console(m)
    assert not e
    e.console(m)
    assert e
