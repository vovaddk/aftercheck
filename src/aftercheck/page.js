// Runs inside the page and reports what a visitor and a search engine can see there.
({ mask, width }) => {
  const clean = (text) => (text || '').replace(/\s+/g, ' ').trim().slice(0, 200);
  const masked = (el) => mask !== '' && el.closest(mask) !== null;
  const visible = (el) => {
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
  };
  const all = (selector) => [...document.querySelectorAll(selector)].filter((el) => !masked(el));
  const seen = (selector) => all(selector).filter(visible);
  const path = (address) => {
    try {
      const url = new URL(address, location.href);
      return url.origin === location.origin ? url.pathname : url.origin + url.pathname;
    } catch {
      return address;
    }
  };
  const label = (el) =>
    clean(el.innerText || el.value || el.getAttribute('aria-label') || el.title || el.querySelector('img')?.alt);
  const meta = (name) => all(`meta[name="${name}" i]`).map((el) => el.content.trim()).join(', ');

  const buttons = seen(
    'button, [role=button], input[type=submit], input[type=button], a.button, a.btn, a[class*="button"], a[class*="btn"]',
  );
  const forms = seen('form').map((form) => {
    const fields = [...form.elements]
      .filter((el) => el.name && el.type !== 'hidden' && el.type !== 'submit' && visible(el))
      .map((el) => el.name);
    return JSON.stringify({
      to: path(form.getAttribute('action') || location.href),
      method: (form.getAttribute('method') || 'get').toLowerCase(),
      fields: [...new Set(fields)].sort(),
    });
  });

  const structured = [];
  const types = (node) => {
    if (Array.isArray(node)) return node.forEach(types);
    if (node === null || typeof node !== 'object') return;
    if (node['@type']) structured.push([].concat(node['@type']).join('+'));
    if (node['@graph']) types(node['@graph']);
  };
  for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
    try {
      types(JSON.parse(script.textContent));
    } catch {
      structured.push('broken JSON');
    }
  }

  const boxes = {};
  for (const name of ['header', 'nav', 'main', 'aside', 'footer', 'form']) {
    const el = seen(name)[0];
    if (!el) continue;
    const box = el.getBoundingClientRect();
    boxes[name] = [box.x + scrollX, box.y + scrollY, box.width, box.height].map(Math.round);
  }

  const report = {
    headings: seen('h1, h2, h3, h4, h5, h6').map((el) => `${el.tagName.toLowerCase()} ${clean(el.innerText)}`),
    buttons: buttons.map(label).filter(Boolean),
    menu: seen('nav a[href], [role=navigation] a[href]').map((el) => `${label(el)} → ${path(el.href)}`),
    forms,
    broken_images: seen('img')
      .filter((el) => el.currentSrc && el.complete && el.naturalWidth === 0)
      .map((el) => el.currentSrc),
    title: clean(document.title),
    description: clean(meta('description')),
    canonical: document.querySelector('link[rel="canonical"]')?.href || '',
    robots: [meta('robots'), meta('googlebot')].filter(Boolean).join(', ').toLowerCase(),
    structured,
    overflow: Math.max(0, document.documentElement.scrollWidth - width),
    boxes,
    body_class: document.body?.className || '',
  };
  // Last, because it changes the page: text under a mask must not be compared.
  if (mask !== '') document.querySelectorAll(mask).forEach((el) => (el.style.visibility = 'hidden'));
  report.lines = (document.body?.innerText || '').split('\n').map(clean).filter(Boolean).slice(0, 3000);
  return report;
}
