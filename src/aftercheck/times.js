// Runs inside the page. Gives every printed time and date one fixed value.
//
// All pictures "before" are older than all pictures "after". A clock printed by the server therefore
// looks like a change made by the update, and no number of repeated loads can tell the two apart.
() => {
  let language = document.documentElement.lang || 'en';
  try {
    new Intl.DateTimeFormat(language);
  } catch {
    language = 'en';
  }
  const quote = (text) => text.replace(/[.*+?^${}()|[\]\\/-]/g, '\\$&');
  const both = [...new Set([language, 'en'])];

  const months = new Set();
  for (const lang of both) {
    for (const month of ['long', 'short']) {
      // With a day next to it, because many languages then use another form of the name.
      for (const options of [{ month }, { month, day: 'numeric' }]) {
        const format = new Intl.DateTimeFormat(lang, { ...options, timeZone: 'UTC' });
        for (let i = 0; i < 12; i++) {
          const name = format.formatToParts(Date.UTC(2026, i, 15)).find((part) => part.type === 'month')?.value;
          if (name && /\p{L}/u.test(name)) months.add(quote(name));
        }
      }
    }
  }
  const month = `(?:${[...months].sort((a, b) => b.length - a.length).join('|')})`;

  const ago = new Set(['\\d+ mins? ago']); // the way WordPress writes minutes
  for (const lang of both) {
    for (const style of ['long', 'short']) {
      const format = new Intl.RelativeTimeFormat(lang, { style });
      for (const unit of ['second', 'minute', 'hour', 'day', 'week', 'month', 'year']) {
        // These numbers cover the plural forms of all languages.
        for (const count of [1, 2, 3, 5, 11, 21, 100]) {
          const text = format.format(-count, unit);
          if (text.includes(count)) ago.add(quote(text).replace(String(count), '\\d+'));
        }
      }
    }
  }

  const start = '(?<![\\p{L}\\d])';
  const end = '(?![\\p{L}\\d])';
  const rules = [
    [[...ago].sort((a, b) => b.length - a.length).join('|'), '1 hour ago'],
    ['\\d{4}-\\d{2}-\\d{2}|\\d{1,2}([./])\\d{1,2}\\1\\d{4}', '2000-01-01'],
    [`\\d{1,2}\\.? ${month}(?:,? \\d{4})?|${month} \\d{1,2}(?:st|nd|rd|th)?(?:,? \\d{4})?`, '1 January 2000'],
    ['\\d{1,2}:\\d{2}(?::\\d{2})?(?:\\s?[ap]\\.?m\\.?)?', '00:00'],
  ].map(([source, fixed]) => [new RegExp(`${start}(?:${source})${end}`, 'giu'), fixed]);

  const walker = document.createTreeWalker(document.body ?? document.documentElement, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (!/\d/.test(node.data) || node.parentElement?.closest('script, style, noscript, textarea')) continue;
    const text = rules.reduce((result, [pattern, fixed]) => result.replace(pattern, fixed), node.data);
    if (text !== node.data) node.data = text;
  }
}
