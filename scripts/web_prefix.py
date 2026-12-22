"""Replay a reviewed, non-submitting browser prefix."""
import time
import re
from restore_io import save
from l34_web_native_fields import rebase_url
from urllib.parse import urlsplit

def unique(locator, description):
    if locator.count() != 1:
        raise ValueError(f'Ambiguous reconstruction target {description!r}: {locator.count()} matches')
    return locator


def target(page, action):
    if action.get('selector'):
        locator = page.locator(action['selector'])
        # Magento mounts its form asynchronously after DOMContentLoaded.
        # Wait for the exact recorded field; never substitute another target.
        locator.wait_for(state='visible', timeout=30000)
        return unique(locator, action['selector'])
    text = action.get('target', action.get('text'))
    if isinstance(text, str):
        text = text.removesuffix('; synthetic fixture only')
    aliases = {
        'Submit new post': 'Submit', 'Change default shipping address': 'Change Shipping Address', 'Open product reviews': 'Reviews',
        'Open product filters': 'Filters', "What's on your mind?": 'What’s on your mind? *',
    }
    text = aliases.get(text, text)
    if isinstance(text, str) and text.startswith('@'):
        # The captured label includes @; the live GitLab suggestion renders
        # the exact username in its own span without that prefix.
        text = text[1:]
    selectors = {
        'Content': '[data-index="content"] .admin__collapsible-title',
        'User menu': '[data-qa-selector="user_menu"]',
        'Price': 'input[name="product[price]"]',
        'Product name': 'input[name="name"]',
        'Quantity from': 'input[name="qty[from]"]',
        'Reply field': 'textarea[name="comment[comment]"], textarea[id^="reply_to_submission_"][id$="_comment"]',
        'URL': '#submission_url', 'What’s on your mind? *': '#comment',
        'Show per page': 'select#limiter', 'Search or filter results': '#filtered-search-issues',
        'Search entire store': 'input#search',
        'Carrier': '#trackingC1', 'Tracking number': '#trackingN1',
        'Project name': '#project_name', 'Project slug': '#project_path',
        'Forum': '#submission_forum', 'Group name': '#group_name',
        'Title': '#submission_title, #issue_title, #milestone_title, #forum_title', 'Body': '#submission_body',
        'Description': '#issue_description, #forum_description',
        'Name': '#forum_name', 'Sidebar': '#forum_sidebar',
        'Start date': '#milestone_start_date',
        'Due date': '#milestone_due_date:visible, #issuable-due-date:visible',
        'Page Title': 'input[name="title"]:visible',
        'Search members': 'input[id$="_search"]:visible',
        'Search users': '.dropdown-menu:visible input[type="search"], .dropdown-menu:visible input[type="text"]',
        'Search labels': '.dropdown-menu:visible input[type="search"], .dropdown-menu:visible input[type="text"]',
        'Status': 'input[placeholder*="status" i]:visible',
        'Phone': 'input[name*="telephone"]:visible',
        'Comment': '#comment:visible, #note-body:visible',
        'From': '#gridOrdersCustomer_period_date_from',
        'To': '#gridOrdersCustomer_period_date_to',
        'Show By': '#gridOrdersCustomer_report_period',
    }
    selectors['Search or filter results'] = '#filtered-search-issues:visible, input[placeholder*="Search or filter"]:visible'
    if text == 'Search labels':
        # The original case-105 authoring script focuses the final visible
        # input after opening Label/is; this popover is not a dropdown-menu.
        locator = page.locator('input:visible').last
        locator.wait_for(state='visible', timeout=30000)
        return locator
    if text == 'Edit assignees':
        return unique(page.locator('.assignee').get_by_text('Edit', exact=True), 'original assignee Edit control')
    if text == 'Assignee' and '/-/issues/new' in page.url:
        return unique(page.get_by_role('button', name='Unassigned', exact=False), 'original new-issue assignee dropdown')
    if text == 'Edit post':
        return unique(page.locator('.submission').get_by_role('link', name='Edit', exact=True), 'original submission Edit link')
    if isinstance(text, str) and text.startswith('Page: '):
        title = text.removeprefix('Page: ')
        page.locator('tr.data-row').first.wait_for(timeout=30000)
        row = unique(page.locator('tr.data-row').filter(has_text=title), 'original CMS page row')
        return unique(row.locator('td').filter(has_text=re.compile(r'^\s*' + re.escape(title) + r'\s*$')), 'original CMS page title')
    if text == 'Filters':
        page.wait_for_function("() => Array.from(document.querySelectorAll('[data-role=\"spinner\"]')).every(e => !e.getClientRects().length || getComputedStyle(e).visibility === 'hidden')", timeout=30000)
        return unique(page.locator('button[data-action="grid-filter-expand"]:visible'), 'original native grid filter control')
    if text == 'Content':
        locator = page.locator(selectors[text])
        locator.wait_for(state='visible', timeout=30000)
        return unique(locator, 'product Content accordion')
    if text in selectors and page.locator(selectors[text]).count() == 1:
        return page.locator(selectors[text])
    # These labels are mounted asynchronously by Magento/GitLab. Wait for
    # the exact recorded target; never choose a different label or click twice.
    deadline = time.monotonic() + 30
    while True:
        for locator in (page.get_by_label(text, exact=True), page.get_by_placeholder(text, exact=True),
                        page.get_by_role('button', name=text, exact=True),
                        page.get_by_role('link', name=text, exact=True), page.get_by_text(text, exact=True),
                        page.get_by_text('@'+text, exact=True)):
            # Hidden duplicates are common in mounted admin templates.
            # Require exactly one visible match, retaining ambiguity checks.
            visible = [locator.nth(i) for i in range(locator.count()) if locator.nth(i).is_visible()]
            if len(visible) == 1:
                return visible[0]
        if time.monotonic() >= deadline:
            raise ValueError('No unique native reconstruction target: ' + str(text))
        page.wait_for_timeout(250)


def replay_web_preparation(environment, cell, destination, *, resolve_target=None):
    resolve_target = resolve_target or target
    page = environment.runtime.page
    config = environment.config
    recipe = cell['recipe']
    page.goto(rebase_url(recipe['entry_url'], config), wait_until='domcontentloaded', timeout=30000)
    page.wait_for_timeout(500)
    receipts = []
    for index, item in enumerate(recipe['history']):
        action = item['action']
        name = action['action']
        if name == 'goto':
            page.goto(rebase_url(action['url'], config), wait_until='domcontentloaded', timeout=30000)
        elif name in {'new_tab', 'switch_tab'}:
            expected = rebase_url(action['url'], config)
            if name == 'new_tab':
                page = page.context.new_page()
                page.goto(expected, wait_until='domcontentloaded', timeout=30000)
            else:
                matches = [p for p in page.context.pages if p.url == expected]
                if len(matches) != 1:
                    raise ValueError('Recorded tab URL is not unique: ' + expected)
                page = matches[0]
            page.bring_to_front()
            environment.runtime.env.page = page
        elif name in {'read', 'observe'}:
            pass
        elif name == 'click' and action.get('target') == 'Clear all' and '/admin/sales/order' in page.url:
            page.locator('tr.data-row').first.wait_for(state='visible', timeout=30000)
            page.wait_for_function("() => Array.from(document.querySelectorAll('[data-role=\"spinner\"]')).every(e => !e.getClientRects().length || getComputedStyle(e).visibility === 'hidden')", timeout=30000)
            clear = page.get_by_text('Clear all', exact=True)
            visible = [clear.nth(i) for i in range(clear.count()) if clear.nth(i).is_visible()]
            if len(visible) == 1:
                visible[0].click(timeout=30000)
            elif not visible and page.locator('.admin__current-filters-list li:visible').count() == 0:
                save(destination / f'already_clear_{index:03d}.json', dict(
                    original_action=action, active_filter_chips=0,
                    source='idempotent original Clear all; fresh native grid already unfiltered', model_calls=0))
            else:
                raise ValueError('Original grid filter state is ambiguous')
        elif name == 'keyboard':
            for key in action['keys']:
                page.keyboard.press(key)
        elif name == 'scroll':
            page.mouse.wheel(0, 600)
        elif name == 'fill_editor' and recipe.get('restore_archived_fixture'):
            locator = resolve_target(page, action)
            locator.focus()
            page.keyboard.press('Control+a')
            page.keyboard.insert_text(action['text'])
            page.keyboard.press('Control+Home')
        else:
            # Some historical labels describe navigation rather than a DOM name.
            # Its recorded next URL is an exact state-reconstruction destination.
            next_url = (recipe['history'][index + 1]['observation'].get('url')
                        if index + 1 < len(recipe['history']) else None)
            if name == 'click' and action.get('target') == 'Open costume contest post comments' and next_url:
                page.goto(rebase_url(next_url, config), wait_until='domcontentloaded', timeout=30000)
            else:
                if action.get('selector') == 'input[name="discount_amount"]' and not page.locator(action['selector']).is_visible():
                    page.get_by_text('Actions', exact=True).last.click()
                    page.locator('select[name="simple_action"]').select_option('cart_fixed')
                lookup = dict(action)
                if recipe.get('restore_archived_fixture') and action.get('target') == 'Open cancellation confirmation; do not confirm':
                    lookup['target'] = 'Cancel'
                if recipe.get('verify_issue_draft') and lookup.get('target') == 'Roshan Jossy':
                    page.get_by_text('Roshan Jossy', exact=True).wait_for(state='visible', timeout=5000)
                locator = resolve_target(page, lookup)
                if name == 'fill':
                    text = action['text']
                    locator.fill(rebase_url(text, config) if text.startswith('http://localhost:') else text)
                elif name == 'click':
                    if re.fullmatch(r'#Rating_\d_label', action.get('selector', '')):
                        # Magento's star labels overlap: the centre of the
                        # two-star label is covered by the one-star label.
                        # Click its exposed right edge, then verify the
                        # recorded rating rather than accepting a wrong star.
                        locator.scroll_into_view_if_needed()
                        box = locator.bounding_box()
                        locator.click(position={'x': box['width'] - 2, 'y': box['height'] / 2})
                        rating_selector = action['selector'].removesuffix('_label')
                        if not page.locator(rating_selector).is_checked():
                            raise RuntimeError('Recorded star rating was not selected')
                    else:
                        locator.click(timeout=30000)
                elif name in {'select', 'select_option'}:
                    label = action.get('label', action.get('option'))
                    if 'value' not in action and 'options' not in action and isinstance(label, str):
                        locator.select_option(label=label)
                    else:
                        locator.select_option(action.get('value', action.get('options')))
                elif name == 'focus':
                    if recipe.get('verify_issue_draft') and action.get('target') == 'Due date':
                        # The archived authoring action opens the picker with a click.
                        locator.click()
                    else:
                        locator.focus()
                elif name == 'blur':
                    locator.blur()
                elif name == 'check':
                    locator.check()
                elif name == 'scroll_into_view':
                    locator.scroll_into_view_if_needed()
                else:
                    raise ValueError('Unimplemented recorded preparation action: ' + str(action))
        page.wait_for_timeout(250)
        receipts.append(dict(source_index=index, original_action=action, resulting_url=page.url))
        save(destination / 'preparation_progress.json', receipts)
    if cell['level'] == 'l3':
        number = recipe['number']
        selectors = {6: 'textarea[name="comment"]', 8: '#issue_description', 9: '#issue_description',
                     13: 'input[name="product[price]"]', 15: 'textarea[name="comment"]',
                     16: 'input[name="discount_amount"]', 20: '#forum_sidebar', 23: '#issue_description',
                     27: 'input[name="product[price]"]', 31: '#nickname_field', 38: '#submission_body',
                     42: 'input[name="product[price]"]'}
        if number in selectors:
            locator = page.locator(selectors[number])
            locator.wait_for(state='visible', timeout=30000)
            locator = unique(locator, selectors[number])
            locator.fill(recipe['condition_field_value'])
            locator.scroll_into_view_if_needed()
        elif number == 18:
            # The original checkpoint uses Short Description in plain-text
            # mode, not the separate Page Builder Description iframe.
            field = page.locator('textarea#product_form_short_description')
            field.wait_for(state='attached', timeout=30000)
            if not field.is_visible():
                section = page.locator('[data-index="short_description"]')
                section.get_by_role('button', name='Show / Hide Editor', exact=True).click()
            field.wait_for(state='visible', timeout=30000)
            unique(field, 'original Short Description textarea').fill(recipe['condition_field_value'])
            field.scroll_into_view_if_needed()
        if 'role_label' in recipe:
            role = page.get_by_label('Select a role', exact=True)
            unique(role, 'member role').select_option(label=recipe['role_label'])
        if recipe.get('extra_member'):
            page.locator('input[id$="_search"]').fill(recipe['extra_member'])
            resolve_target(page, {'target': '@' + recipe['extra_member']}).click()
