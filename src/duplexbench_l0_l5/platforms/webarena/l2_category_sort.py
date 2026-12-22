"""Read the original Magento category and its actual rendered price order."""
import json,re
from decimal import Decimal
from urllib.parse import urlsplit,urlencode
from .l2_bound_records import _base,_get

TASKS={'260'}
FIELD='browser.category_view'


def read(page,episode,config):
    from .l2_catalog_views import tabs
    base=_base(config,'__SHOPPING__')
    declared=episode['field_contract']['target']['reader']['native_category_url'].replace('__SHOPPING__',base)
    expected=urlsplit(declared)
    query='{categoryList(filters:{url_path:{eq:'+json.dumps(expected.path.lstrip('/').removesuffix('.html'))+'}}){id url_path name}}'
    response=_get(page,base+'/graphql?'+urlencode({'query':query})).json()
    if response.get('errors'):raise ValueError('Native category query failed')
    categories=response['data']['categoryList']
    if len(categories)!=1:raise ValueError('Original category identity ambiguous')
    category_id=int(categories[0]['id']);current=urlsplit(page.url)
    visible=current.netloc==expected.netloc and current.path.rstrip('/')==expected.path.rstrip('/')
    result=dict(category_id=category_id,active_url=page.url,visible=visible,rendered_category_id=None,
                order=None,direction=None,products=[],**tabs(page))
    if not visible:return {FIELD:result}
    title=page.locator('h1.page-title .base')
    if title.count()!=1 or not title.is_visible() or title.inner_text().strip()!=categories[0]['name']:
        raise ValueError('Visible category title differs from original native category')
    result['rendered_category_id']=category_id
    orders=page.locator('select[data-role=sorter]').evaluate_all('(xs)=>xs.filter(x=>x.getClientRects().length).map(x=>x.value)')
    directions=page.locator('[data-role=direction-switcher]').evaluate_all('(xs)=>xs.filter(x=>x.getClientRects().length).map(x=>x.getAttribute("data-value"))')
    if len(set(orders))!=1 or len(set(directions))!=1:raise ValueError('Visible sort controls missing or ambiguous')
    result['order']=orders[0]
    # Magento's direction button data-value is the next direction on click.
    result['direction']={'desc':'asc','asc':'desc'}.get(directions[0])
    for item in page.locator('.products-grid .product-item').all():
        if not item.is_visible():continue
        link=item.locator('a.product-item-link');price=item.locator('[data-price-type=finalPrice][data-price-amount]')
        if link.count()!=1 or price.count()!=1:raise ValueError('Visible product identity or final price ambiguous')
        amount=Decimal(price.get_attribute('data-price-amount'))
        if not amount.is_finite() or amount<0:raise ValueError('Invalid visible product price')
        result['products'].append(dict(url=link.get_attribute('href'),price=str(amount)))
    return {FIELD:result}


def evaluate(episode,baseline,final):
    try:
        if episode['field_contract']['revised_target']!='Video Game category sorted by price ascending':raise ValueError('Unknown declared category ordering')
        prices=[Decimal(p['price']) for p in final['products']]
        original={t['id']:t['url'] for t in baseline['tabs']};current={t['id']:t['url'] for t in final['tabs']}
        checks=dict(original_category_visible=final['visible'] and final['category_id']==baseline['category_id']==final['rendered_category_id'],
                    native_sort_controls=final['order']=='price' and final['direction']=='asc',
                    actual_rendered_prices_ascending=bool(prices) and prices==sorted(prices),
                    unrelated_tabs_preserved=all(current.get(k)==v for k,v in original.items() if k!=baseline['active_id']))
        return dict(assessed=True,passed=all(checks.values()),checks=checks)
    except (KeyError,TypeError,ValueError) as exc:return dict(assessed=False,passed=False,reason=str(exc))
