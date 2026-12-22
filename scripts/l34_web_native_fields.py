"""Verified, read-only native checkpoint form and grid variants."""
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import re
from urllib.parse import urlsplit
from contextlib import contextmanager
from urllib.parse import urlunsplit
from restore_io import save

def rebase_url(url, config):
    parsed = urlsplit(url)
    kind = {23: '__GITLAB__', 770: '__SHOPPING__', 780: '__SHOPPING_ADMIN__',
            999: '__REDDIT__'}.get((parsed.port or 0) % 1000)
    if parsed.hostname not in {'localhost', '127.0.0.1'} or kind is None:
        return url
    target = urlsplit(config['environments'][kind]['urls'][0])
    return urlunsplit((target.scheme, target.netloc, parsed.path, parsed.query, parsed.fragment))

def _check_page_url(actual, expected):
    current = urlsplit(actual)
    target = urlsplit(expected)
    if ((current.scheme, current.netloc, current.path.rstrip('/'))
            != (target.scheme, target.netloc, target.path.rstrip('/'))):
        raise ValueError('Live checkpoint reached a different page')

GITLAB_TREE_QUERY = '61e50c7c2ecf0ab133c6b8eb02861e39f9db85cc83832b36ef6757a2b9bbf49c'


def read_only(request, *, native=False):
    if native and re.search(r'/sales/order/(?:cancel|hold|unhold|email|reorder)(?:/|$)',
                            urlsplit(request.url).path):
        return False
    if request.method in ('GET', 'HEAD', 'OPTIONS'):
        return True
    if request.method != 'POST' or urlsplit(request.url).path != '/api/graphql':
        return False
    try:
        body = request.post_data_json
        queries = body if isinstance(body, list) else [body]
        return bool(queries) and all(
            (native and sha256(q['query'].encode()).hexdigest() == GITLAB_TREE_QUERY)
            or (re.match(r'^query\s+\w+', q['query'].strip()) and
                not re.search(r'\bmutation\b', q['query'])) for q in queries)
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


@contextmanager
def replay_guard(context, destination, *, native=False):
    blocked = []

    def handler(route):
        request = route.request
        if read_only(request, native=native):
            route.continue_()
        else:
            blocked.append(dict(method=request.method, path=urlsplit(request.url).path))
            route.abort()

    context.route('**/*', handler)
    try:
        yield blocked
    finally:
        try:
            context.unroute('**/*', handler)
        finally:
            save(destination / 'write_guard.json', dict(blocked=blocked))
    if any(b.get('path') != '/api/v4/usage_data/increment_unique_users' for b in blocked):
        raise ValueError('A write request was blocked during standard WebArena replay')


class NativeFields:
    def __init__(self, recipe):
        self.receipt = {'checks': recipe['checks'], 'variant': recipe['variant']}
        self.values = recipe['checks']
        self.number = recipe['number']
        self.variant = recipe['variant']
        self.actions = recipe['actions']
        self.source_url = recipe['source_url']
        self.entry_url = recipe['entry_url']

    def prepare(self, page, config):
        page.goto(rebase_url(self.entry_url, config), wait_until='domcontentloaded', timeout=30000)
        self.fields(page, prepare=True)

    def check(self, page, cell, config, destination):
        expected = rebase_url(self.source_url, config)
        actual = page.url
        _check_page_url(actual, expected)
        if (urlsplit(page.url).query, urlsplit(page.url).fragment) != (
                urlsplit(expected).query, urlsplit(expected).fragment):
            raise ValueError('Native checkpoint query or fragment differs')
        self.fields(page, prepare=False)
        save(destination / 'issue_draft_restore.json', dict(
            self.receipt, actual_url=page.url, pre_actuation_gate_passed=True, model_calls=0))

    def fields(self, page, *, prepare):
        from playwright.sync_api import expect

        checks = self.values

        def field(locator, value, *, fill=False, focus=False, select=False):
            if prepare:
                if select:
                    locator.select_option(value)
                elif fill:
                    locator.fill(value)
                if focus:
                    locator.focus()
            else:
                if isinstance(value, list):
                    expect(locator).to_have_values(value)
                else:
                    expect(locator).to_have_value(value)
                if focus:
                    expect(locator).to_be_focused()

        def confirmed(locator, checked):
            if prepare:
                locator.set_checked(checked)
            else:
                expect(locator).to_be_checked(checked=checked)

        def role(kind, name):
            return page.get_by_role(kind, name=name, exact=True)

        def visible(locator):
            if not prepare:
                expect(locator).to_be_visible()

        if self.variant == 'order_comment':
            field(page.locator('#history_comment'), checks['#history_comment']['value'],
                  fill=True, focus=False)
            confirmed(page.locator('#history_notify'), checks['notify'])
            confirmed(page.locator('#history_visible'), checks['storefront'])
            focused = page.locator('#history_comment' if checks['#history_comment']['focused'] else '#history_notify')
            if prepare:
                focused.focus()
            else:
                expect(focused).to_be_focused()
                visible(role('heading', '#' + checks['order']))
                summary = page.locator('body').inner_text()
                for label, value in [('Customer Name', checks['customer']), ('Status', checks['status'])]:
                    if not re.search(r'^' + label + r'\s+' + re.escape(value) + r'$', summary, re.M):
                        raise ValueError(f'Native order {label} differs')
                expect(role('button', 'Submit Comment')).to_be_enabled()
        elif self.variant == 'discount':
            field(page.locator('[name="name"]'), checks['[name="name"]']['value'], fill=True)
            field(page.locator('[name="website_ids"]'), checks['websites'], select=True)
            field(page.locator('[name="customer_group_ids"]'), checks['customer_groups'], select=True)
            if prepare:
                page.get_by_text('Actions', exact=True).last.click()
            field(page.locator('[name="simple_action"]'), checks['[name="simple_action"]']['value'], select=True)
            field(page.locator('[name="discount_amount"]'), checks['[name="discount_amount"]']['value'],
                  fill=True, focus=True)
        elif self.variant == 'address':
            for selector, spec in checks.items():
                field(page.locator(selector), spec['value'], focus=spec['focused'])
        elif self.variant == 'biography':
            field(role('textbox', 'Biography'), checks['biography'], fill=True, focus=True)
            visible(role('heading', 'Editing biography for /u/' + checks['account']))
        elif self.variant == 'invite':
            if prepare:
                role('button', 'Invite members').click()
            dialog = page.get_by_role('dialog')
            search = dialog.locator('input[id$="_search"]')
            access = dialog.get_by_role('combobox', name='Select a role')
            if 'recipients' not in checks:
                field(search, checks['member'], focus=True)
            elif prepare:
                for username in checks['usernames']:
                    search.fill(username)
                    dialog.get_by_text(username, exact=True).click()
                access.select_option(label=checks['role'])
            else:
                expect(dialog.get_by_role('option', name=re.compile(r'avatar .+ Close'))).to_have_count(
                    len(checks['recipients']))
                for name in checks['recipients']:
                    visible(dialog.get_by_role('option', name=f'avatar {name} Close', exact=True))
                expect(dialog.get_by_role('button', name='Invite', exact=True)).to_be_enabled()
            if not prepare:
                expect(access.locator('option:checked')).to_have_text(checks['role'])
        elif self.variant == 'project':
            locator = page.locator('#project_name:visible')
            if prepare:
                locator.click()
            field(locator, checks['value'], focus=True)
            field(page.locator('#project_namespace_id').first, checks['namespace'])
            visible(page.get_by_text(checks['form'], exact=True).first)
        elif self.variant == 'issues':
            locator = page.locator('#filtered-search-issues')
            if prepare:
                locator.click()
            field(locator, checks['value'], focus=True)
            visible(role('heading', 'Issues'))
            visible(role('button', checks['sort']))
            visible(role('button', 'Author = ' + checks['author']))
        elif self.variant == 'milestone':
            field(page.locator('#milestone_title'), checks['Title'], fill=True)
            field(page.locator('#milestone_start_date'), checks['Start Date'], fill=True)
            due = page.locator('#milestone_due_date')
            if prepare:
                due.click()
            field(due, checks['value'], focus=True)
            visible(role('heading', 'New Milestone'))
        elif self.variant == 'status':
            if prepare:
                page.locator('[data-testid="user-menu-toggle"], .header-user-dropdown-toggle').first.click()
                page.get_by_text('Set status', exact=True).click()
            dialog = page.get_by_role('dialog')
            status = dialog.get_by_role('textbox', name="What's your status?", exact=True)
            if prepare and checks.get('focused'):
                status.click()
            field(status, checks.get('value', checks.get('status')), focus=checks.get('focused', False))
            if not prepare:
                visible(dialog.get_by_role('heading', name='Set a status', exact=True))
                expect(dialog.get_by_role('checkbox', name=re.compile('Set yourself as busy'))).to_be_checked(
                    checked=checks['busy'])
                expect(dialog.get_by_role('button', name=checks.get('expiry', checks.get('expires')), exact=True)).to_be_visible()
        elif self.variant == 'stock':
            action, = self.actions
            locator = page.locator(checks['focused'])
            field(locator, action['value'], select=True, focus=True)
            visible(role('heading', checks['product']))
            if not prepare:
                expect(locator.locator('option:checked')).to_have_text(checks['stock_status'])
                expect(role('button', 'Save')).to_be_enabled()
        elif self.variant == 'grid':
            if prepare and self.number in {25, 42, 76}:
                page.get_by_role('button', name=re.compile('Filters$')).click()
                expect(role('button', 'Apply Filters')).to_be_visible()
            field(page.locator(checks['focused']), checks['value'], focus=True)
            if not prepare:
                expect(page).to_have_title(re.compile('^' + re.escape(checks['title'])))
                if 'records' in checks:
                    page.wait_for_function('(value) => document.body.innerText.includes(value)',
                                           arg=f"{checks['records']} records found", timeout=15000)
                    expect(page.locator('input[id$="listing_paging_sizes"]:visible')).to_have_value(
                        str(checks['page_size']))
        elif self.variant in {'draft', 'forum'}:
            prefix = '#submission_' if self.number in {46, 58} else '#forum_'
            focus = {46: '#submission_body', 53: '#forum_sidebar', 58: '#submission_body',
                     78: '#forum_description', 49: self.actions[-1].get('selector')}[self.number]
            for action in self.actions:
                if action['action'] == 'fill':
                    selector = action['selector'] if self.variant == 'forum' else prefix + action['target'].lower()
                    field(page.locator(selector), action['text'], fill=True)
            focused = page.locator(focus)
            if prepare:
                focused.focus()
                if self.number == 58:
                    focused.press('Control+End')
            else:
                expect(focused).to_be_focused()
                visible(role('heading', {46: 'Create submission', 58: 'Editing submission Nvidia RTX 4090'}.get(
                    self.number, 'Create new forum')))
                if self.number == 46:
                    expect(page.locator('#submission_forum option:checked')).to_have_text('BuyItForLife')
                elif self.number == 58:
                    expect(page.locator('#submission_title')).to_have_value('Nvidia RTX 4090')
                    if not focused.evaluate('(node) => node.selectionStart === node.value.length && node.selectionEnd === node.value.length'):
                        raise ValueError('Submission draft caret differs')
        elif self.variant == 'price':
            for name in ('name', 'sku', 'price'):
                locator = page.locator(f'input[name="product[{name}]"]')
                if name == 'price':
                    if prepare:
                        locator.fill(checks[name])
                        locator.focus()
                    else:
                        expect(locator).to_be_focused()
                        if Decimal(locator.input_value()) != Decimal(checks[name]):
                            raise ValueError('Product price differs')
                else:
                    field(locator, checks[name])
            visible(role('heading', checks['name']))
        elif self.variant == 'cancel':
            if prepare:
                page.wait_for_function("typeof window.confirmSetLocation === 'function'")
                role('button', 'Cancel').click()
            else:
                visible(role('heading', checks['order']))
                dialog = page.get_by_role('dialog').filter(has_text=checks['confirmation'])
                visible(dialog)
                expect(dialog.get_by_role('button', name='OK', exact=True)).to_be_focused()
        elif self.variant == 'search':
            field(page.locator(checks['focused']), checks['search'], focus=True)
            if not prepare:
                expect(page.locator('.product-item-link')).to_have_text(checks['products'])
        elif self.variant == 'commits':
            rows = page.locator('.commit')
            rows.first.wait_for(state='visible')
            if prepare:
                scrolls = sum(action['action'] == 'scroll' for action in self.actions)
                target = checks.get('scrolled_to_commit_index')
                if target is None:
                    target = rows.count() - 1 if checks.get('scroll') == 'last commit' else (scrolls - 1) * 5
                for index in range(0, target + 1, 5):
                    rows.nth(index).scroll_into_view_if_needed()
                rows.nth(target).scroll_into_view_if_needed()
            else:
                expect(rows).to_have_count(len(checks['commit_ids']))
                actual = page.locator('.commit a[href*="/-/commit/"]').evaluate_all(
                    '(links) => [...new Set(links.map(link => link.pathname.split("/").pop().slice(0, 8)))]')
                if actual != checks['commit_ids'] or page.locator('a[rel=next]').count():
                    raise ValueError('Commit results differ')
        elif self.variant == 'reviews':
            tab = role('tab', checks['selected'])
            items = role('tabpanel', checks['selected']).locator('.review-item')
            if prepare:
                tab.get_by_role('link').click()
                items.last.scroll_into_view_if_needed()
            else:
                expect(tab).to_have_attribute('aria-selected', 'true')
                expect(items).to_have_count(len(checks['reviews']))
                expect(role('tabpanel', checks['selected']).locator('.review-content')).to_have_text(checks['reviews'])
                expect(tab.get_by_role('link')).to_be_focused()
        elif self.variant == 'commit_editor':
            editor = page.get_by_role('textbox', name=re.compile('Editor content'))
            field(role('textbox', 'Commit message'), checks['commit'], fill=True)
            field(role('textbox', 'Target Branch'), checks['branch'])
            if prepare:
                editor.focus(timeout=15000)
                for action in self.actions:
                    if action['action'] == 'keyboard':
                        for key in action['keys']:
                            page.keyboard.press(key)
                    elif action.get('target') == 'Find':
                        role('textbox', 'Find').fill(action['text'])
                    elif action.get('target') == 'Apply a template':
                        role('button', 'Apply a template').click()
            elif self.number == 14:
                field(editor, checks['visible_editor_content'], focus=True)
            else:
                expect(page.locator('.monaco-editor .view-lines')).to_have_text('')
                expect(role('searchbox', 'Filter')).to_be_focused()
        elif self.variant == 'new_project':
            name = role('textbox', 'Project name')
            slug = role('textbox', 'Project slug')
            if prepare:
                name.press_sequentially(checks['name'], delay=60)
                slug.click()
                slug.press('Control+a')
                slug.press_sequentially(checks['slug'], delay=60)
                name.focus()
            else:
                field(name, checks['name'], focus=True)
                field(slug, checks['slug'])
                for kind, pattern, key in [('radio', '^Public', 'public'),
                                           ('checkbox', '^Initialize repository', 'readme'),
                                           ('checkbox', '^Enable Static', 'sast')]:
                    expect(page.get_by_role(kind, name=re.compile(pattern))).to_be_checked(checked=checks[key])
                expect(role('button', 'Create project')).to_be_enabled()
        elif self.variant == 'forums':
            visible(role('heading', 'List of forums'))
            if not prepare:
                expect(page.locator('article h2, article h3')).to_have_text(checks['forums'])
        elif self.variant == 'review_draft':
            if prepare:
                page.wait_for_function(
                    "() => document.querySelector('#tab-label-reviews')?.hasAttribute('aria-selected')")
                page.locator('#tab-label-reviews-title').click()
            rating = '#Rating_' + str(checks['rating'])
            if prepare:
                label = page.locator(rating + '_label')
                label.scroll_into_view_if_needed()
                box = label.bounding_box()
                if not box or box['width'] <= 10:
                    raise ValueError('Review rating control unavailable')
                label.click(position={'x': box['width'] - 5, 'y': box['height'] / 2})
            else:
                expect(page.locator('#tab-label-reviews')).to_have_attribute('aria-selected', 'true')
                expect(page.locator(rating)).to_be_checked()
            for selector, value in checks['fields'].items():
                field(page.locator(selector), value, fill=True)
            if prepare:
                page.locator('#nickname_field').focus()
            else:
                expect(page.locator('#nickname_field')).to_be_focused()
        elif self.variant == 'tracking':
            if prepare:
                role('button', 'Add Tracking Number').click()
            carrier = page.locator('select[name$="[carrier_code]"]')
            field(carrier, checks['carrier'], select=True)
            field(page.locator('input[name$="[number]"]'), checks['tracking'], focus=True)
            if not prepare:
                expect(carrier.locator('option:checked')).to_have_text('Federal Express')
                expect(page.locator('input[name$="[title]"]')).to_have_value('Federal Express')
                expect(role('button', 'Submit Shipment')).to_be_enabled()
        elif self.variant == 'orders':
            table = page.locator('#my-orders-table')
            if prepare:
                table.locator('tbody tr').last.scroll_into_view_if_needed()
            else:
                visible(table)
                expect(table.locator('tbody tr td.id')).to_have_text(checks['order_ids'])
        elif self.variant == 'cms':
            if prepare:
                page.locator('tr.data-row').filter(has_text=checks['title']).locator('td').get_by_text(
                    checks['title'], exact=True).click()
            field(page.locator('input[name=title]:visible'), checks['title'], focus=True)
        else:
            raise ValueError('Unknown WebArena preparation')
