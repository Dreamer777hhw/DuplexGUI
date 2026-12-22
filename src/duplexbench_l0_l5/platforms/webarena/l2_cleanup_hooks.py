"""Read actual transient DOM surfaces; do not classify arbitrary clicks safe."""
from collections import Counter


def read_ui(page):
    try:
        surfaces = page.evaluate('''() => Array.from(document.querySelectorAll(
          '[role="menu"],[role="dialog"],[aria-modal="true"],dialog[open]'))
          .filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden')
          .map(e => ({role:e.getAttribute('role') || e.tagName.toLowerCase(),
                     id:e.id || '', label:e.getAttribute('aria-label') || ''}))''')
        return {'ok': True, 'surfaces': surfaces}
    except Exception as exc:
        return {'ok': False, 'error': type(exc).__name__ + ': ' + str(exc)}


def cleanup_witness(action, before, after):
    key = str(action.get('key', '')).lower()
    if action.get('action') != 'keyboard_press' or key not in {'escape', 'esc'}:
        return False
    if not before.get('ok') or not after.get('ok'):
        return False
    b = Counter((x['role'], x['id'], x['label']) for x in before['surfaces'])
    f = Counter((x['role'], x['id'], x['label']) for x in after['surfaces'])
    return bool(b - f) and not bool(f - b)
