"""Track task workspaces by Page identity, including model-created tabs."""
from urllib.parse import urlsplit
import hashlib
import json
import os
from pathlib import Path


def origin(url):
    value = urlsplit(url)
    return (value.scheme, value.netloc) if value.netloc else None


class WorkspacePages:
    def __init__(self, tasks):
        self.origins = {key: {origin(url) for url in task['resolved_start_urls']}
                        for key, task in tasks.items()}
        self.roots = {}
        self.owners = {}
        self.current = 'task_a'

    def register(self, page, key):
        self.roots[page] = key
        self.owners[page] = key

    def active(self, page):
        if page in self.roots:
            key = self.roots[page]
        else:
            # A newly opened blank tab belongs to the task that opened it.
            # On navigation, a unique task origin supplies observable ownership.
            matches = [key for key, origins in self.origins.items()
                       if origin(page.url) is not None and origin(page.url) in origins]
            if len(matches) == 1:
                key = matches[0]
            else:
                key = self.owners.get(page, self.owners.get(page.opener, self.current))
        self.owners[page] = key
        self.current = key
        return key


class DesktopFocusError(RuntimeError):
    """The observed native desktop cannot be assigned to one browser page."""


def configure_native_focus_driver():
    """Disable forced focus on Playwright's own CDP session before it starts.

    A second user CDP session cannot undo an override owned by Playwright's
    session. A process-local Node preload adjusts that one initialization
    request instead; installed Playwright files remain untouched.
    """
    import playwright
    connection = Path(playwright.__file__).parent/'driver/package/lib/server/chromium/crConnection.js'
    preload = Path(__file__).with_name('native_focus_driver.cjs')
    if not connection.is_file() or not preload.is_file():
        raise DesktopFocusError('Native focus driver hook is unavailable for this Playwright installation')
    os.environ['DUPLEXBENCH_NATIVE_FOCUS_CONNECTION'] = str(connection)
    option = '--require=' + json.dumps(str(preload))
    current = os.environ.get('NODE_OPTIONS', '')
    if option not in current:
        os.environ['NODE_OPTIONS'] = (current + ' ' + option).strip()
    return dict(revision='native_focus_snapshot_v2',driver_connection=str(connection),
                driver_connection_sha256=hashlib.sha256(connection.read_bytes()).hexdigest(),
                preload=str(preload),preload_sha256=hashlib.sha256(preload.read_bytes()).hexdigest(),
                scope='native desktop child process only',focus_emulation=False)


def visible_page(env, *, required=False):
    visible = [page for page in env.context.pages
               if not page.is_closed()
               and page.evaluate("document.visibilityState === 'visible'")]
    if len(visible) == 1:
        return visible[0]
    if len(visible) > 1 and required:
        # Multiple browser windows may each have a visible selected tab.
        focused = [page for page in visible if page.evaluate('document.hasFocus()')]
        if len(focused) == 1:
            return focused[0]
    if required:
        raise DesktopFocusError(f'Expected one native visible task page, found {len(visible)}')
    return None


def synchronize_visible_page(env, *, required=False):
    """Update only BrowserGym's pointer; never bring a browser tab forward."""
    page = visible_page(env, required=required)
    if page is not None:
        env._activate_page_from_js(page)
    return page
