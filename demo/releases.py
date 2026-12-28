"""Releases of the demo plugin and theme. Each one breaks a single thing, or nothing."""

from __future__ import annotations

import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = "halfmoon-orders"
THEME = "halfmoon"
BASE_VERSION = "1.0.0"
SLUGS = {"plugin": PLUGIN, "theme": THEME}
MAIN_FILES = {"plugin": "halfmoon-orders.php", "theme": "style.css"}


@dataclass(frozen=True)
class Release:
    kind: str
    version: str
    title: str
    # The verdict a careful person would give. None of these is tuned to what the tool says.
    expected: str
    # (file, text that occurs exactly once, replacement)
    edits: tuple[tuple[str, str, str], ...] = ()


P = "halfmoon-orders.php"
JS = "assets/orders.js"

RELEASES: tuple[Release, ...] = (
    # Nothing is broken in these.
    Release("plugin", "1.0.1", "harmless: comments only", "ok", ((P, "/**\n * Save a posted order.", "/**\n * Save an order that was posted."),)),
    Release(
        "plugin", "1.0.2", "harmless: scripts rewritten, same behaviour", "ok",
        ((JS, "const settings = window.halfmoonOrders;", "const settings = Object.freeze({ ajax: window.halfmoonOrders.ajax });"),),
    ),
    Release("theme", "1.0.1", "harmless: CSS reordered", "ok", (("style.css", "a { color: #7a3b12; }\nimg { max-width: 100%; height: auto; }", "img { max-width: 100%; height: auto; }\na { color: #7a3b12; }"),)),
    # Broken plugin releases.
    Release("plugin", "1.1.0", "fatal error on every page", "rollback", ((P, "add_shortcode(\n\t'halfmoon_products',", "halfmoon_missing_function();\nadd_shortcode(\n\t'halfmoon_products',"),)),
    Release("plugin", "1.1.1", "fatal error on the contact page only", "rollback", ((P, "$sent = halfmoon_handle_order();", "$sent = halfmoon_handle_orders();"),)),
    Release("plugin", "1.1.2", "syntax error", "rollback", ((P, "const HALFMOON_PRODUCTS = array(", "const HALFMOON_PRODUCTS = array(("),)),
    Release("plugin", "1.2.0", "order form is gone", "rollback", ((P, "'halfmoon_order_form',\n\tstatic function (): string {", "'halfmoon_order_form',\n\tstatic function (): string {\n\t\treturn '';"),)),
    Release("plugin", "1.2.1", "order form looks fine but does not save", "rollback", ((P, "return $id > 0;", "return $id < 0;"),)),
    Release("plugin", "1.2.2", "phone field dropped from the form", "look", ((P, '\t\t\t\t<label>Phone <input name="phone" type="tel" autocomplete="tel"></label>\n', ""),)),
    Release("plugin", "1.3.0", "JavaScript error stops the basket", "rollback", ((JS, "const settings = window.halfmoonOrders;", "const settings = window.halfmoonOrders.settings.current;"),)),
    Release("plugin", "1.3.1", "script file missing from the package", "rollback", ((JS, "*", ""),)),
    Release("plugin", "1.4.0", "noindex on every page", "rollback", ((P, "\t'wp_head',\n\tstatic function () {", "\t'wp_head',\n\tstatic function () {\n\t\techo '<meta name=\"robots\" content=\"noindex\">';"),)),
    Release("plugin", "1.4.1", "structured data is broken JSON", "look", ((P, "wp_json_encode( $data ) . \"</script>", "rtrim( wp_json_encode( $data ), '}' ) . \"</script>"),)),
    Release("plugin", "1.5.0", "PHP warning, visible only in debug.log", "look", ((P, "\t'wp_footer',\n\tstatic function () {", "\t'wp_footer',\n\tstatic function () {\n\t\t$count = $undefined_basket;"),)),
    Release("plugin", "1.5.1", "every page 1.5 s slower", "look", ((P, "\t'wp_enqueue_scripts',\n\tstatic function () {", "\t'wp_enqueue_scripts',\n\tstatic function () {\n\t\tusleep( 1500000 );"),)),
    # Broken theme releases.
    Release("theme", "1.1.0", "sidebar falls under the content", "look", (("style.css", "grid-template-columns: minmax(0, 1fr) 280px;", "grid-template-columns: minmax(0, 1fr);"),)),
    Release("theme", "1.1.1", "pages wider than a phone screen", "look", (("style.css", "\t.layout { grid-template-columns: minmax(0, 1fr); }", "\t.layout { grid-template-columns: 640px; }"),)),
    Release("theme", "1.1.2", "button and link colour changed", "look", (("style.css", "a { color: #7a3b12; }", "a { color: #1257c4; }"),)),
    Release("theme", "1.2.0", "main menu is gone", "rollback", (("header.php", "<?php wp_nav_menu( array( 'theme_location' => 'primary', 'container' => false ) ); ?>", ""),)),
    Release("theme", "1.2.1", "page heading is gone", "look", (("singular.php", "<h1><?php the_title(); ?></h1>", ""),)),
    Release("theme", "1.2.2", "page title lost", "look", (("functions.php", "\t\tadd_theme_support( 'title-tag' );\n", ""),)),
    Release("theme", "1.3.0", "contact page redirects to the front page", "rollback", (("functions.php", "add_action(\n\t'wp_enqueue_scripts',", "add_action(\n\t'template_redirect',\n\tstatic function () {\n\t\tif ( is_page( 'contact' ) ) {\n\t\t\twp_safe_redirect( home_url( '/' ) );\n\t\t\texit;\n\t\t}\n\t}\n);\n\nadd_action(\n\t'wp_enqueue_scripts',"),)),
    Release("theme", "1.3.1", "content is empty on pages and posts", "rollback", (("singular.php", "<?php the_content(); ?>", ""),)),
)  # fmt: skip


def find(kind: str, version: str) -> Release:
    return next(r for r in RELEASES if (r.kind, r.version) == (kind, version))


def _sources(kind: str) -> dict[str, str]:
    folder = HERE / kind
    return {
        path.relative_to(folder).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def build(release: Release, target: Path) -> Path:
    """Write the release as a zip, the way a vendor would ship it."""
    files = _sources(release.kind)
    for name, old, new in release.edits:
        if old == "*":
            del files[name]
            continue
        if files[name].count(old) != 1:
            raise ValueError(f"{release.kind} {release.version}: text to replace is not unique in {name}")
        files[name] = files[name].replace(old, new)
    main = MAIN_FILES[release.kind]
    files[main] = re.sub(r"(Version: |_VERSION = ')1\.0\.0", rf"\g<1>{release.version}", files[main])
    archive = target / f"{SLUGS[release.kind]}-{release.version}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
        for name, text in files.items():
            handle.writestr(f"{SLUGS[release.kind]}/{name}", text)
    return archive


def build_all(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    base = [Release(kind, BASE_VERSION, "the working version", "ok") for kind in SLUGS]
    for release in [*base, *RELEASES]:
        build(release, target)


def install(built: Path, content: Path, kind: str, version: str) -> None:
    slug = SLUGS[kind]
    folder = content / f"{kind}s"
    shutil.rmtree(folder / slug, ignore_errors=True)
    with zipfile.ZipFile(built / f"{slug}-{version}.zip") as archive:
        archive.extractall(folder)
