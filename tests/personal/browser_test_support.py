"""Use the selected system browser, or Playwright's bundled Chromium."""
import os
import sys


def chrome_options() -> dict[str, str]:
    executable = os.environ.get("SPL_TEST_BROWSER")
    if not executable and sys.platform == "darwin":
        executable = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return {"executable_path": executable} if executable else {}
