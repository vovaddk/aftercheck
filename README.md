# aftercheck

[![CI](https://github.com/vovaddk/aftercheck/actions/workflows/ci.yml/badge.svg)](https://github.com/vovaddk/aftercheck/actions/workflows/ci.yml)

Did that WordPress update break the site, and should you roll it back?

`aftercheck` looks at a WordPress site before and after an update and tells you what stopped working. It can also do the updates itself, one at a time, so you know which one is to blame, and put the old version back.

![Report with the verdict "Roll it back"](docs/report.png)

```console
$ aftercheck update --yes
plugin:halfmoon-orders                   1.0.0 -> 1.0.1
theme:halfmoon                           1.0.0 -> 1.2.0
ROLL IT BACK  http://127.0.0.1:5219

[ok] plugin halfmoon-orders 1.0.0 -> 1.0.1

[rollback] theme halfmoon 1.0.0 -> 1.2.0
  rollback  The menu is gone  (/ and 6 more)
              About -> /about/, Contact -> /contact/, Gallery -> /gallery/, Home -> /, News -> /news/
  look      The page looks different  (/ and 6 more)
  ...

To undo:
  aftercheck rollback 20261227-130829 --item theme:halfmoon --yes
```

## What makes it different from comparing screenshots

A plain before/after picture test fails on every real site: adverts, dates, sliders, "you may also like" blocks. People stop reading its alarms after a week. `aftercheck` does two things about that.

**It keeps the page still.** Time in the browser is frozen and moved by hand in equal steps, `Math.random` always gives the same numbers, animations are finished, lazy images are loaded. Times and dates printed by the server ("10:18", "3 minutes ago", "27 December 2026") get one fixed value. Two loads of the same page then usually give the same picture, to the pixel.

**It measures what is left.** Every page is loaded several times before and several times after the update (3 times, or 6 when the page changes by itself). The difference between two loads of the *same* version is the noise of that page. A change counts only if every "before" differs from every "after" by more than that. There is no fixed "2% is fine" number. For things that can be counted, such as headings, buttons and errors, the rule is the same: the counts before and after must not overlap.

And it checks much more than the picture:

| Area | What is compared |
| --- | --- |
| Server | status code, redirects, response time, login page, REST API, sitemap, `robots.txt` |
| PHP | errors printed on the page and new entries in `debug.log` |
| Browser | uncaught JavaScript errors, console errors, files and images that no longer load |
| Content | forms and their fields, buttons, menu items, headings, amount of text |
| Search engines | title, description, canonical address, `noindex`, structured data |
| Looks | screenshots for desktop and phone, page wider than the screen |
| Behaviour | your own scenarios: open, fill in, click, see |

`aftercheck rules` lists every rule with its default severity. You can change it in the settings.

## Install

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```console
git clone https://github.com/vovaddk/aftercheck
cd aftercheck
uv sync
uv run playwright install --only-shell chromium
```

On Linux add `--with-deps` to the last command if Chromium misses system libraries.

## Use

Write a settings file and see which pages would be checked. Neither command changes the site.

```console
uv run aftercheck init https://example.com
uv run aftercheck pages
```

Pages come from your list and from the sitemap. Because twenty blog posts share one template, only one page of every template type is added, up to `max_pages`. Pages you list yourself are always checked. There is a pause between page loads.

### You update, it checks

Works for any site, also without access to the server.

```console
uv run aftercheck snap
# now update the site
uv run aftercheck check
```

### It updates and checks

Needs [WP-CLI](https://wp-cli.org/) on the same computer or on the server behind SSH. Fill in `[wp]` in the settings.

```console
uv run aftercheck update          # only shows the plan
uv run aftercheck update --yes
```

1. The first snapshot is taken.
2. The database is exported, and the copy is checked: it must have an ending and every table.
3. For each update: the old files are packed, the update runs, a new snapshot is compared with the one before.
4. It stops at the first update that broke something. `--keep-going` goes on, unless no page works any more.

If it broke something, the report has the command that undoes it (put `uv run` in front when you work from this folder):

```console
uv run aftercheck rollback --yes
```

This makes a fresh copy of the database and puts the old files back. **The database is not touched unless you add `--with-database`**, because orders and comments made since the update would be lost. If a plugin changed its tables during the update, old code may meet a newer database; aftercheck cannot see that for you. With `--with-database` all updates of the run are undone together, because the old database belongs to the old versions. Tables that an update added stay behind.

### When an update dies in the middle

Every step is written to a journal before it starts. After a crash, `aftercheck recover` tells you what was half-done, and `aftercheck recover --yes` puts the old files back and removes the maintenance page. Until then it refuses to start another update. A rollback that was interrupted goes on when you run it again. If you repaired the site yourself, `aftercheck recover --give-up` only closes the interrupted run.

### Scenarios

```toml
[[scenario]]
name = "Contact form can be sent"
writes = true
steps = [
  { open = "/contact/" },
  { fill = "input[name=your-name]", with = "Test, please ignore" },
  { click = "text=Send" },
  { see = "Thank you" },
]
```

A scenario may only read, unless it says `writes = true` **and** the settings say `allow_writes = true`. Without that, requests that change something are stopped in the browser: anything but GET, WooCommerce basket links, and pages or script requests that redirect to one. To see where a redirect leads, aftercheck asks for such an address itself first, so it reaches the site twice. A plugin that changes data on a plain link cannot be recognised, so do not click such links in a scenario. Passwords come from the environment: `{ fill = "#pass", with_env = "SHOP_PASSWORD" }`.

### In CI

| Exit code | Meaning |
| --- | --- |
| 0 | nothing broke |
| 10 | something changed, a person should look |
| 20 | something broke, roll it back |
| 1 | aftercheck could not do its job; this says nothing about the site |
| 2 | wrong command line |

Next to the HTML report there is `report.json` with the same content.

The report is one file and loads nothing from the internet. All text from the site is escaped, and a content security policy stops the browser from running anything else. The slider works with the arrow keys.

![Before/after slider in the report](docs/slider.png)

## How well does it work?

I built a small bakery site on real WordPress 7.2 with things that make picture tests fail: an advert with a random colour, height and number, a list of posts in random order, clocks, a slider, an endless animation, a cookie banner. Then I made 23 releases of its plugin and theme. 3 of them are harmless, each of the others breaks one thing. I wrote down the verdict I expected before the first run.

| Release | What is wrong with it | Should say | Says | First reason |
| --- | --- | --- | --- | --- |
| halfmoon 1.0.1 | harmless: CSS reordered | ok | ok |  |
| halfmoon 1.1.0 | sidebar falls under the content | look | look | The page looks different |
| halfmoon 1.1.1 | pages wider than a phone screen | look | look | The page is wider than the screen |
| halfmoon 1.1.2 | button and link colour changed | look | look | The page looks different |
| halfmoon 1.2.0 | main menu is gone | rollback | rollback | The menu is gone |
| halfmoon 1.2.1 | page heading is gone | look | look | The page looks different |
| halfmoon 1.2.2 | page title lost | look | look | Page title is gone |
| halfmoon 1.3.0 | contact page redirects to the front page | rollback | rollback | Form is gone: customer, message, phone |
| halfmoon 1.3.1 | content is empty on pages and posts | rollback | rollback | Form is gone: customer, message, phone |
| halfmoon-orders 1.0.1 | harmless: comments only | ok | ok |  |
| halfmoon-orders 1.0.2 | harmless: scripts rewritten, same behaviour | ok | ok |  |
| halfmoon-orders 1.1.0 | fatal error on every page | rollback | rollback | Fatal error: There has been a critical error on this website. Learn more about troubleshooting WordPress. |
| halfmoon-orders 1.1.1 | fatal error on the contact page only | rollback | rollback | Fatal error: There has been a critical error on this website. Learn more about troubleshooting WordPress. |
| halfmoon-orders 1.1.2 | syntax error | rollback | rollback | Fatal error: There has been a critical error on this website. Learn more about troubleshooting WordPress. |
| halfmoon-orders 1.2.0 | order form is gone | rollback | rollback | Form is gone: customer, message, phone |
| halfmoon-orders 1.2.1 | order form looks fine but does not save | rollback | rollback | Scenario fails: Order form can be sent |
| halfmoon-orders 1.2.2 | phone field dropped from the form | look | look | Form changed: field phone is gone |
| halfmoon-orders 1.3.0 | JavaScript error stops the basket | rollback | rollback | Scenario fails: A product goes into the basket |
| halfmoon-orders 1.3.1 | script file missing from the package | rollback | rollback | Scenario fails: A product goes into the basket |
| halfmoon-orders 1.4.0 | noindex on every page | rollback | rollback | Search engines are told not to index the page |
| halfmoon-orders 1.4.1 | structured data is broken JSON | look | look | Structured data is broken |
| halfmoon-orders 1.5.0 | PHP warning, visible only in debug.log | look | look | Warning: Undefined variable $undefined_basket in wp-content/plugins/halfmoon-orders/halfmoon-orders.php |
| halfmoon-orders 1.5.1 | every page 1.5 s slower | look | look | The server answers slower |

- Faults noticed: 20 of 20. The verdict was the expected one for 23 of 23 releases.
- False alarms: 0 in 20 checks of an unchanged site. That is 280 comparisons of a page at one screen size.

Every result with its reasons is in [docs/benchmark.json](docs/benchmark.json).

An earlier measurement was less kind. A harmless theme release was called "look", because the demo plugin prints the time and all pictures "after" are taken later than all pictures "before". Repeating loads cannot reveal that, so printed times now get a fixed value. All numbers above were measured again after that change, with the same releases and the same expected verdicts.

What these numbers do not say: I made both the faults and the tool, so real updates will break things in ways I did not think of. One small site is not a shop with forty plugins. The measurements ran on one Windows computer that was busy with other work.

Repeat it with:

```console
uv run python -m demo.benchmark faults faults.json
uv run python -m demo.benchmark quiet quiet.json --repeats 20
uv run python -m demo.benchmark table faults.json quiet.json
```

## Limits

- It sees what a visitor sees who is not logged in. The admin area, e-mails, payments and cron jobs are not checked, apart from the login page answering.
- A page cache can hide the effect of an update. When a response header says that a cache answered, the verdict is at least "look"; not every cache says so. Clearing it is up to you. If your pages are always cached and you know that updates clear the cache, set `cached = "note"` under `[severity]`.
- Only the first 12,000 pixels of a page are compared as a picture.
- When a page changes its height and has noise at the same time, the picture shows only a part of the changed area.
- Times and dates in the text are replaced before the comparison, so a wrong date is not noticed. Numbers that slowly grow, such as a visitor counter, and names of weekdays are not recognised; mask them if they cause alarms.
- One browser: Chromium.
- `update` refuses WordPress multisite and leaves out plugins that are links to another folder.
- Rolling back WordPress itself downloads the old version from wordpress.org again. Files that only the new version had stay behind.
- PHP keeps compiled code and looks for changed files every few seconds. aftercheck waits 3 seconds after it replaced files. If `opcache.revalidate_freq` of the site is higher, set `code_cache_seconds` under `[wp]`. With `opcache.validate_timestamps=0` PHP does not look at all, so aftercheck would test the old code and call it fine: use `snap`, update, restart PHP, then `check`. The same goes for a rollback: restart PHP after it.
- Snapshots and database copies stay in `.aftercheck` (or `backup_dir`) until you delete them. Copies of a database hold personal data.
- The SSH part is tested against a shell that treats arguments the way an SSH server does, not against a real server.

## Development

```console
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest                  # needs Chromium, no WordPress
uv run pytest -m wordpress     # real WordPress and database
uv run python -m demo          # start the demo site and play with it
```

The last two need PHP with the `mysqli`, `gd`, `intl` and `zip` extensions, and outside Windows also the MySQL command line programs (`mysql`, `mysqldump`). WordPress and WP-CLI are downloaded once into `~/.cache/aftercheck-demo` and checked against pinned checksums. On Windows a portable MariaDB is downloaded too (about 100 MB). Elsewhere, point these variables at a MySQL or MariaDB server where the user may create databases:

```console
export AFTERCHECK_DEMO_DB_HOST=127.0.0.1 AFTERCHECK_DEMO_DB_PORT=3306
export AFTERCHECK_DEMO_DB_USER=root AFTERCHECK_DEMO_DB_PASSWORD=secret
```

Without PHP or a database the WordPress tests are skipped on your computer. In CI they fail instead.

## Not affiliated

This is an independent project. It is not made or approved by WordPress, WooCommerce or WP-CLI, and their names belong to their owners. The Halfmoon bakery on the demo site does not exist.

## License

[MIT](LICENSE)
