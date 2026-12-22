// Keep every task, score and command in the document for readers without JS.
const one = (s, root = document) => root.querySelector(s);
const all = (s, root = document) => Array.from(root.querySelectorAll(s));
const menu = one('#menu');
const nav = one('nav');
function closeMenu() {
  menu.setAttribute('aria-expanded', 'false');
}
menu.addEventListener('click', () => {
  menu.setAttribute('aria-expanded', String(menu.getAttribute('aria-expanded') !== 'true'));
});
document.addEventListener('click', event => {
  if (!menu.contains(event.target)) closeMenu();
});
nav.addEventListener('keydown', event => {
  if (event.key === 'Escape') { closeMenu(); menu.focus(); }
});
nav.addEventListener('focusout', event => {
  if (!nav.contains(event.relatedTarget)) closeMenu();
});

function selectTab(group, chosen) {
  for (const tab of all('[role=tab]', group)) {
    const active = tab === chosen;
    tab.setAttribute('aria-selected', String(active));
    tab.tabIndex = active ? 0 : -1;
    one(tab.hash).hidden = !active;
  }
}
for (const group of all('.switcher')) {
  const strip = one('.tabs', group);
  strip.setAttribute('role', 'tablist');
  const tabs = all('a', strip);
  tabs.forEach((tab, i) => {
    const panel = one(tab.hash);
    tab.setAttribute('role', 'tab');
    tab.setAttribute('aria-controls', panel.id);
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);
    tab.addEventListener('click', event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey) return;
      event.preventDefault();
      selectTab(group, tab);
      history.replaceState(null, '', tab.hash);
    });
    tab.addEventListener('keydown', event => {
      const next = { ArrowRight:i+1, ArrowLeft:i-1, End:tabs.length-1, Home:0, ' ':i }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      const target = tabs[(next + tabs.length) % tabs.length];
      target.focus();
      target.click();
    });
  });
  selectTab(group, tabs[0]);
}

// Never pool architectures or compare missing scores as zero.
const table = one('#table-1 table');
const headings = all('thead th', table);
const groups = Array.from(table.tBodies, body => ({ body, rows:all('tr:not(.group)', body) }));
const reset = one('#reset');
const statusText = one('#sort-info');
const hints = statusText.textContent;
const filters = all('#filters button');
const sets = ['', '12', '34', '5'];
const scrollBox = one('.scroll');
function originalOrder() {
  for (const th of headings) th.removeAttribute('aria-sort');
  for (const {body, rows} of groups) body.append(...rows);
  statusText.textContent = hints;
}
function showColumns(set, filter) {
  originalOrder();
  const visible = headings.map(({dataset:{group}}) =>
    !set || !group || set.includes(group) || (set === '5' && group === 'base')
  );
  for (const row of table.rows) {
    if (row.classList.contains('group')) row.cells[0].colSpan = visible.filter(Boolean).length;
    else Array.from(row.cells).forEach((cell, i) => { cell.hidden = !visible[i]; });
  }
  filters.forEach((btn, i) => btn.setAttribute('aria-pressed', String(filter === i)));
  scrollBox.scrollLeft = 0;
  reset.hidden = !set;
}
filters.forEach((b,i) => b.addEventListener('click', () => showColumns(sets[i], i)));
reset.addEventListener('click', () => { showColumns('', 0); filters[0].focus(); });
for (const link of all('[data-see]')) {
  link.addEventListener('click', () => {
    const level = link.dataset.see;
    showColumns(level, level === '5' ? 3 : -1);
    statusText.textContent = 'L' + level + ' scores · ' + one('#l' + level + ' h3').textContent;
  });
}
headings.forEach((th, index) => {
  const button = one('button', th);
  button.addEventListener('click', () => {
    const current = th.getAttribute('aria-sort');
    const asc = current ? current === 'descending' : index === 0;
    originalOrder();
    th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');
    for (const {body, rows} of groups) {
      const sorted = [...rows].sort((a,b) => {
        const x = a.cells[index].textContent;
        const y = b.cells[index].textContent;
        if (x === '—' || y === '—') return Number(x === '—') - Number(y === '—');
        return (asc ? 1 : -1) * (index ? Number(x)-Number(y) : x.localeCompare(y));
      });
      body.append(...sorted);
    }
    statusText.textContent = button.getAttribute('aria-label').slice(8) +
      (asc ? ' ↑' : ' ↓') + ' within each architecture.';
    reset.hidden = false;
  });
});

// Direct links work for panels and figures inside disclosures.
function reveal() {
  const target = document.getElementById(location.hash.slice(1));
  if (!target) return;
  const tab = document.getElementById('tab-' + target.id);
  if (tab) selectTab(tab.closest('.switcher'), tab);
  const detail = target.closest('details');
  if (detail) detail.open = true;
  if (tab || detail) (tab ? tab.closest('.switcher') : target).scrollIntoView();
}
window.addEventListener('hashchange', reveal);
reveal();
if ('IntersectionObserver' in window) {
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      const link = one('#links a[href="#' + entry.target.id + '"]');
      if (entry.isIntersecting) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    }
  }, {rootMargin:'-15% 0px -64% 0px'});
  all('main > section').forEach(section => observer.observe(section));
}

for (const button of all('[data-copy]')) {
  const label = one('span', button);
  label.setAttribute('aria-live', 'polite');
  button.addEventListener('click', async () => {
    const code = document.getElementById(button.dataset.copy);
    try {
      await navigator.clipboard.writeText(code.textContent);
      label.textContent = 'Copied';
    } catch {
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      label.textContent = 'Text selected';
    }
    setTimeout(() => { label.textContent = 'Copy'; }, 2000);
  });
}

const viewer = one('#viewer');
const picture = one('img', viewer);
const frame = one('.zoom-scroll');
for (const link of all('[data-zoom]')) {
  link.addEventListener('click', event => {
    if (!viewer.showModal || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    const img = one('img', link);
    picture.src = img.src;
    picture.alt = img.alt;
    picture.classList.remove('enlarged');
    one('#pdf').href = link.href;
    viewer.showModal();
    frame.scrollTo(0,0);
  });
}
picture.addEventListener('click', event => {
  const x = event.offsetX / picture.clientWidth, y = event.offsetY / picture.clientHeight;
  picture.classList.toggle('enlarged');
  frame.scrollTo(x*picture.clientWidth-frame.clientWidth/2, y*picture.clientHeight-frame.clientHeight/2);
});
one('#close').addEventListener('click', () => viewer.close());
viewer.addEventListener('click', event => {
  if (event.target === viewer) viewer.close();
});
