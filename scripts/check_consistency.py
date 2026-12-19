#!/usr/bin/env python3
"""Consistency checks across the 22 main pages of TweetFeed.

Run from the repo root (frontend-stage/ or frontend-prod/):
    python3 scripts/check_consistency.py

Exits 0 on pass, 1 on any check failure, 2 on missing pages.

Why this exists: TweetFeed has 30 HTML pages copy-pasted with no templating.
Site-wide changes are replicated by hand or one-shot scripts, and drift
between pages happens silently. Real bugs caught by this kind of check:
nav order on agents.html (2026-04-25), missing canonical on feed.html
(2026-04-12), GA4+Matomo lingering in prod (2026-04-11), wrong footer
pattern on agents.html at creation (2026-04-19).
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import random
import re
import sys
import urllib.request
import yaml
from pathlib import Path

# The 22 user-facing main pages - the ones that share nav, footer, analytics,
# and canonical patterns, and get the full check suite below (nav order,
# canonical, analytics, footer, meta-description length, single h1).
# Excluded, verified via ls 2026-07-16 (the old comment's today.html/tos.html
# flat-file stubs and SB Admin 2 scaffolds are long gone, removed 2026-05-11
# and earlier - not the current reason for any exclusion below):
#   - 404.html: its own template, no shared nav; only noindex polarity applies.
#   - tag/<slug>/index.html, tags/index.html, ioc-types/index.html + the
#     scripts/templates/*.j2 they're rendered from: checked separately by
#     landing_pages() (footer pattern only, not the full suite here).
MAIN_PAGES = [
    "about/index.html", "agents/index.html", "api/index.html", "campaigns/index.html",
    "changelog/index.html", "dashboard/index.html", "docs/index.html", "feeds/index.html",
    "graphs/index.html", "hunt/index.html", "index.html", "researchers/index.html",
    "search/index.html", "trends/index.html", "tos/index.html", "privacy/index.html",
    "threat-intelligence-guide/index.html", "malicious-urls/index.html",
    "malicious-domains/index.html", "malicious-ips/index.html",
    "malicious-hashes-md5/index.html", "malicious-hashes-sha256/index.html",
    "blocklists/index.html",
]

# Direct link to the feedback issue form, added 2026-08-01 to replace the
# GitHub issue chooser (which forced an extra click before a user could
# actually write anything). See check_feedback_cta / check_no_chooser_link.
FEEDBACK_URL = "https://github.com/0xDanielLopez/TweetFeed/issues/new?template=feedback.yml"
# Split so this file itself doesn't trip a literal grep for the fragment.
CHOOSER_URL_FRAGMENT = "issues/new/" + "choose"

sys.path.insert(0, str(Path(__file__).resolve().parent))
import site_ia as ia  # noqa: E402
from render_shell import close_element  # noqa: E402
import subset_fontawesome as fa  # noqa: E402  (icon scan; fonttools is only needed to rebuild)
from year_counts import YEAR_CLAIM_PAGES, YEAR_CLAIM_RE, fetch_year_counts  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
# Only the prod repo (TweetFeed.github.io) carries a CNAME file; the stage
# clone does not. Checks with opposite expectations per repo key off this.
REPO_IS_PROD = (REPO_ROOT / "CNAME").is_file()


def read(name: str) -> str:
    return (REPO_ROOT / name).read_text(encoding="utf-8")


DESKTOP_NAV_RE = re.compile(r'<nav\b[^>]*\bnavbar-expand-lg\b[^>]*\bfixed-top\b[^>]*>', re.I)
MOBILE_NAV_RE = re.compile(
    r'<nav\b(?![^>]*\bnavbar-expand-lg\b)[^>]*\bnavbar-expand\b[^>]*\bd-lg-none\b[^>]*>', re.I
)
DESKTOP_FOOTER_RE = re.compile(r'<footer\b[^>]*\bd-none\b[^>]*\bd-lg-block\b[^>]*>', re.I)
MOBILE_FOOTER_RE = re.compile(r'<footer\b[^>]*\bsticky-footer\b[^>]*\bd-lg-none\b[^>]*>', re.I)


def _block(html: str, anchor: re.Pattern, tag: str) -> str | None:
    """Return the full text of the element the anchor opens, using a balanced
    scanner. A non-greedy `.*?</tag>` is unsafe here: feeds/ ships 3 <nav>
    elements and hunt/ ships 6 (content-level nav.page-toc)."""
    m = anchor.search(html)
    if not m:
        return None
    try:
        return html[m.start():close_element(html, m.start(), tag)]
    except ValueError:
        return None


def extract_desktop_nav(html: str) -> list[str] | None:
    """Ordered hrefs of the left desktop nav: wordmark, primaries, More trigger."""
    block = _block(html, DESKTOP_NAV_RE, "nav")
    if block is None:
        return None
    ul = re.search(r'<ul class="nav navbar-nav navbar-left">(.*?)</ul>', block, re.DOTALL)
    if not ul:
        return None
    return re.findall(r'<a class="nav-link[^"]*"\s+href="([^"]+)"', ul.group(1))


def extract_nav_right(html: str) -> list[str] | None:
    """Ordered hrefs of the right desktop group (search icon, Docs).

    The pre-2026-08-18 checker ignored this group entirely, so drift there was
    invisible."""
    block = _block(html, DESKTOP_NAV_RE, "nav")
    if block is None:
        return None
    ul = re.search(r'<ul class="nav navbar-nav navbar-right">(.*?)</ul>', block, re.DOTALL)
    if not ul:
        return None
    return re.findall(r'<a class="nav-link[^"]*"\s+href="([^"]+)"', ul.group(1))


def extract_desktop_more(html: str) -> list[str] | None:
    """Ordered hrefs inside the desktop More dropdown.

    Without this, 11 of the ~20 nav destinations would be unverified: the
    left-nav extractor only sees the 6 top-level items plus the trigger."""
    block = _block(html, DESKTOP_NAV_RE, "nav")
    if block is None:
        return None
    m = re.search(r'<div class="dropdown-menu[^"]*">', block)
    if not m:
        return None
    try:
        menu = block[m.start():close_element(block, m.start(), "div")]
    except ValueError:
        return None
    return re.findall(r'<a class="dropdown-item[^"]*"\s+href="([^"]+)"', menu)


def extract_mobile_dropdown(html: str) -> list[str] | None:
    """Ordered hrefs of the mobile hamburger dropdown.

    SCOPED to the mobile <nav> on purpose. The previous implementation did a
    bare re.search for the first `<div class="dropdown-menu...">` in the whole
    document and was non-greedy to the first `</div>`. Once the desktop More
    menu was added it silently started reading the WRONG menu (and would have
    truncated at any `<div class="dropdown-divider">`), while still printing
    [PASS]. Separators are therefore <hr class="dropdown-divider">, never a
    <div>, and the class match is a prefix so the Feedback CTA
    (`dropdown-item btn btn-tf nav-cta`) is no longer invisible to this check."""
    block = _block(html, MOBILE_NAV_RE, "nav")
    if block is None:
        return None
    # Since the 14-12 redesign the hamburger opens an in-flow panel
    # (div#tf-mpanel, Bootstrap collapse) instead of a .dropdown-menu. Every
    # destination in it is an <a class="tf-mp-link ..."> in DOM order.
    m = re.search(r'<div class="collapse tf-mpanel[^"]*" id="tf-mpanel">', block)
    if not m:
        return None
    try:
        menu = block[m.start():close_element(block, m.start(), "div")]
    except ValueError:
        return None
    return re.findall(r'<a class="tf-mp-link[^"]*"\s+href="([^"]+)"', menu)


def extract_footer_links(html: str, mobile: bool) -> list[str] | None:
    anchor = MOBILE_FOOTER_RE if mobile else DESKTOP_FOOTER_RE
    cls = "tf-mfoot-link" if mobile else "tf-foot-link"
    block = _block(html, anchor, "footer")
    if block is None:
        return None
    return re.findall(r'<a class="' + cls + r'[^"]*"\s+href="([^"]+)"', block)


def norm(href: str) -> str:
    """Depth- and repo-agnostic form of an href.

    index.html uses 'X/', /<page>/index.html uses '../X/', depth-2 pages use
    '../../X/', and stage's 404.html uses '/tweetfeed-stage/X/'. All are the
    same target. Folding the stage prefix in means 404.html is finally covered
    by the same baseline as every other page instead of being excluded."""
    if href.startswith(("http://", "https://", "#")):
        return href
    h = href.lstrip("./")
    if h.startswith("tweetfeed-stage/"):
        h = h[len("tweetfeed-stage/"):]
    return h


def extract_canonical(html: str) -> str | None:
    m = re.search(r'<link rel="canonical" href="([^"]+)"', html)
    return m.group(1) if m else None


def list_drift(expected: tuple[str, ...], actual: tuple[str, ...]) -> str:
    if expected == actual:
        return "(none)"
    only_expected = [x for x in expected if x not in actual]
    only_actual = [x for x in actual if x not in expected]
    if not only_expected and not only_actual:
        return "same items, different order"
    return f"missing: {only_expected or '[]'} | extra: {only_actual or '[]'}"


def _expected_desktop_nav() -> tuple:
    return tuple([""] + [l.href for l in ia.NAV_PRIMARY] + ["#"])


def _expected_more() -> tuple:
    return tuple(l.href for l in ia.nav_more_links())


def _expected_nav_right() -> tuple:
    return (ia.SEARCH.href, ia.DOCS.href)


def _expected_mobile() -> tuple:
    # Separators are <hr>, so only the anchors are extractable.
    return tuple(l.href for l in ia.nav_mobile_links())


def check_nav_order(pages: list[str]) -> list[str]:
    """Every nav surface must match the IA declared in scripts/site_ia.py.

    This used to derive its baseline by MAJORITY VOTE across pages. That was
    right while edits were manual and drift was per-page, but it inverts under
    a scripted rollout: the renderer writes identical markup everywhere, so a
    uniform mistake simply becomes the baseline and passes green. Comparing
    against the declared IA makes the gate verify intent."""
    failures: list[str] = []
    surfaces = [
        ("desktop nav", extract_desktop_nav, _expected_desktop_nav()),
        ("desktop More menu", extract_desktop_more, _expected_more()),
        ("desktop nav right", extract_nav_right, _expected_nav_right()),
        ("mobile dropdown", extract_mobile_dropdown, _expected_mobile()),
    ]
    for label, extractor, expected in surfaces:
        expected_n = tuple(norm(h) for h in expected)
        for p in pages:
            got = extractor(read(p))
            if got is None:
                failures.append(f"{p}: missing {label} block")
                continue
            got_n = tuple(norm(h) for h in got)
            if got_n != expected_n:
                failures.append(
                    f"{p}: {label} does not match site_ia\n"
                    f"        expected: {list(expected_n)}\n"
                    f"        actual:   {list(got_n)}\n"
                    f"        drift: {list_drift(expected_n, got_n)}"
                )
    return failures


def check_dropdown_menu_count(pages: list[str]) -> list[str]:
    """Exactly one dropdown menu per page: the desktop More (the mobile
    hamburger is an in-flow panel since 14-12, see extract_mobile_dropdown).

    Cheap, and it permanently prevents a third menu from re-breaking any of the
    scoped extractors above."""
    failures: list[str] = []
    for p in pages:
        n = read(p).count('class="dropdown-menu')
        if n != 1:
            failures.append(f"{p}: expected exactly 1 dropdown menu, found {n}")
    return failures


def check_no_div_divider(pages: list[str]) -> list[str]:
    """Separators must be <hr class="dropdown-divider">, never a <div>.

    extract_*_dropdown scans for the balanced close of the menu <div>; a
    `<div class="dropdown-divider"></div>` inside would make an earlier
    non-greedy reader truncate, and it is the semantically wrong element."""
    failures: list[str] = []
    for p in pages:
        if re.search(r'<div[^>]*\bdropdown-divider\b', read(p)):
            failures.append(f"{p}: uses a <div> dropdown-divider; use <hr class=\"dropdown-divider\">")
    return failures


def check_canonicals(pages: list[str]) -> list[str]:
    """Every page must have <link rel='canonical'> pointing to its own URL."""
    failures: list[str] = []
    for p in pages:
        canonical = extract_canonical(read(p))
        if canonical is None:
            failures.append(f"{p}: missing <link rel='canonical' href='...'>")
            continue
        # index.html canonical should be the bare domain (with or without trailing /).
        # Other main pages live at /<name>/index.html and the canonical should
        # be /<name>/ (clean URL, no .html).
        if p == "index.html":
            ok = re.match(r"^https://tweetfeed\.live/?$", canonical)
        else:
            slug = p.split("/", 1)[0]
            ok = canonical.endswith(f"/{slug}/")
        if not ok:
            failures.append(f"{p}: canonical points elsewhere: {canonical}")
    return failures


def check_analytics(pages: list[str]) -> list[str]:
    """Every main page must have the analytics anchor + Umami + Ahrefs scripts."""
    failures: list[str] = []
    for p in pages:
        html = read(p)
        if "<!-- 100% privacy-first analytics -->" not in html:
            failures.append(f"{p}: missing '<!-- 100% privacy-first analytics -->' anchor")
        if "s.tweetfeed.live" not in html:
            failures.append(f"{p}: missing Umami script (s.tweetfeed.live)")
        if "analytics.ahrefs.com" not in html:
            failures.append(f"{p}: missing Ahrefs script (analytics.ahrefs.com)")
    return failures


def check_footers(pages: list[str]) -> list[str]:
    """Every page must have BOTH a desktop footer and a mobile sticky-footer."""
    # Both footers gate on lg (992): desktop d-lg-block (>=992), mobile d-lg-none
    # (<992). Was d-md-block until 2026-06-28; that overlapped both footers at
    # 768-991px (tablet). Do not revert to d-md-block.
    desktop_re = re.compile(r'<footer[^>]*\bd-none\b[^>]*\bd-lg-block\b', re.DOTALL)
    mobile_re = re.compile(r'<footer[^>]*\bsticky-footer\b[^>]*\bd-lg-none\b', re.DOTALL)
    failures: list[str] = []
    for p in pages:
        html = read(p)
        if not desktop_re.search(html):
            failures.append(f"{p}: missing desktop <footer class='... d-none d-lg-block'>")
        if not mobile_re.search(html):
            failures.append(f"{p}: missing mobile <footer class='sticky-footer ... d-lg-none'>")
        # Exactly the two footers above. A third block slips past the regexes
        # (changelog/search shipped a legacy 'bg-white d-lg-none' footer that
        # rendered as a duplicate on mobile until 2026-07-17).
        n = html.count("<footer")
        if n != 2:
            failures.append(f"{p}: expected exactly 2 <footer> blocks, found {n}")
    return failures


def check_footer_parity(pages: list[str]) -> list[str]:
    """Both footers on every page must carry exactly the links site_ia declares.

    check_footers only ever asserted that two <footer> blocks EXIST. That is
    why the footer silently drifted into 4 variants: 33 generated pages had 10
    links, 20 pages had 11, index.html had 13 (the only page linking
    /malicious-ips/ and /feeds/), and tos/index.html omitted Changelog."""
    expected_desktop = tuple(norm(l.href) for l in ia.footer_links())
    expected_mobile = tuple(norm(l.href) for l in ia.footer_links_mobile())
    failures: list[str] = []
    for p in pages:
        html = read(p)
        for mobile, label in ((False, "desktop footer"), (True, "mobile footer")):
            expected = expected_mobile if mobile else expected_desktop
            got = extract_footer_links(html, mobile)
            if got is None:
                failures.append(f"{p}: missing {label} block")
                continue
            got_n = tuple(norm(h) for h in got)
            if got_n != expected:
                failures.append(
                    f"{p}: {label} links do not match site_ia\n"
                    f"        drift: {list_drift(expected, got_n)}"
                )
    return failures


def check_footer_headings(pages: list[str]) -> list[str]:
    """Each footer must carry its own declared column headings, so the columns
    cannot silently collapse back into a one-line run-on row.

    Desktop and mobile are checked separately on purpose: since 2026-08-18 the
    mobile footer is a deliberate subset (see site_ia.FOOTER_MOBILE_COLUMNS),
    not a copy."""
    failures: list[str] = []
    for p in pages:
        html = read(p)
        for mobile, columns, label in (
            (False, ia.FOOTER_COLUMNS, "desktop footer"),
            (True, ia.FOOTER_MOBILE_COLUMNS, "mobile footer"),
        ):
            anchor = MOBILE_FOOTER_RE if mobile else DESKTOP_FOOTER_RE
            block = _block(html, anchor, "footer")
            if block is None:
                failures.append(f"{p}: missing {label} block")
                continue
            for heading, _ in columns:
                if f">{heading}</p>" not in block:
                    failures.append(f"{p}: {label} missing heading {heading!r}")
    return failures


SHELL_HREF_RE = re.compile(
    r'<a class="(?:nav-link|dropdown-item|tf-mp-link|tf-foot-link|tf-mfoot-link|tf-social|tf-foot-wordmark)[^"]*"'
    r'\s+href="([^"]+)"'
)


def check_links_resolve(pages: list[str]) -> list[str]:
    """Every relative nav/footer href must resolve to a file that exists.

    Parity and order checks are not enough: norm() strips leading './' and
    '../', so a depth prefix wrongly glued onto an absolute URL
    ("../../https://github.com/...") normalizes to the correct-looking value
    and passes. Only resolving the path catches it. Depth-2 pages (31 of 56)
    are the highest-risk case, and stage's 404.html is the only page using an
    absolute base."""
    failures: list[str] = []
    for p in pages:
        page_dir = os.path.dirname(p)
        for href in sorted(set(SHELL_HREF_RE.findall(read(p)))):
            if href.startswith(("http://", "https://", "#", "mailto:")):
                continue
            if href.startswith("/tweetfeed-stage/"):
                target = href[len("/tweetfeed-stage/"):] or "index.html"
            elif href.startswith("/"):
                target = href.lstrip("/") or "index.html"
            else:
                target = os.path.normpath(os.path.join(page_dir, href))
            if target in (".", ""):
                target = "index.html"
            path = Path(target) if target.endswith(".html") else Path(target) / "index.html"
            if not (REPO_ROOT / path).is_file():
                failures.append(f"{p}: href {href!r} does not resolve ({path})")
    return failures


DOCS_SIDEBAR_RE = re.compile(r'<aside\b[^>]*\bdocs-sidebar\b[^>]*>', re.I)


def check_docs_sidebar(pages: list[str]) -> list[str]:
    """Every .docs-wrap page must carry the sidebar declared in site_ia, and
    must highlight ITS OWN entry.

    This block used to be copy-pasted and had drifted into seven variants with
    nothing watching it. On all five malicious-* pages `class="active"` sat on
    ../ioc-types/ rather than the page's own link, because the whole aside had
    been copied from ioc-types/. Neither the drift nor the wrong highlight was
    detectable before this check existed."""
    expected = tuple(norm(l.href) for l in ia.docs_sidebar_links())
    failures: list[str] = []
    for p in pages:
        html = read(p)
        if not DOCS_SIDEBAR_RE.search(html):
            continue                      # not a docs-layout page
        block = _block(html, DOCS_SIDEBAR_RE, "aside")
        if block is None:
            failures.append(f"{p}: docs sidebar block is unbalanced")
            continue
        got = tuple(norm(h) for h in re.findall(r'<li><a href="([^"]+)"', block))
        if got != expected:
            failures.append(
                f"{p}: docs sidebar links do not match site_ia\n"
                f"        drift: {list_drift(expected, got)}"
            )
        want_active = ia.docs_sidebar_active_for(p)
        active = re.findall(r'<a href="([^"]+)"[^>]*\bclass="[^"]*\bactive\b', block)
        active_n = [norm(h) for h in active]
        if want_active is None:
            continue
        if active_n != [norm(want_active)]:
            failures.append(
                f"{p}: docs sidebar should highlight {want_active!r}, highlights {active_n}"
            )
        if "<details" not in block:
            failures.append(f"{p}: docs sidebar is not collapsible (<details> missing)")
    return failures


def check_orphan_pages() -> list[str]:
    """Every page directory must be reachable from the nav or the footer.

    Footer parity alone only guarantees every page is equally wrong. This is
    the check that would have caught /malicious-urls/, /malicious-hashes-md5/
    and /malicious-hashes-sha256/ sitting in no footer at all.

    Depth 2 (`*/*/index.html`) is checked too, added 2026-08-23. `tag/<slug>/`
    subdirs get a pass: they are reachable from /tag/ (a real hub page with
    real <a href> links to each) and regenerated daily. Nothing else at depth
    2 gets a pass - in particular campaigns/tfc-*/ permalink pages are NOT
    reached through /campaigns/, despite what the old comment here claimed:
    that hub only ever writes `#tfc-<id>` in-page anchors for its own
    scrollIntoView deep-linking, never an `<a href="tfc-.../">` to a separate
    permalink page, so a stale campaigns/tfc-*/ directory with no other
    inbound link is a true orphan."""
    reachable = set(ia.internal_footer_targets())
    reachable |= {l.href for l in ia.NAV_PRIMARY}
    reachable |= {l.href for l in ia.nav_more_links() if not l.external}
    reachable |= {ia.SEARCH.href, ia.DOCS.href, ""}
    failures: list[str] = []
    for path in sorted(REPO_ROOT.glob("*/index.html")):
        d = path.parent.name + "/"
        if d in reachable:
            continue
        # tag/ subtree is reached through its hub page.
        if d in ("tag/",):
            continue
        failures.append(f"/{d} exists but is linked from neither the nav nor the footer")
    for path in sorted(REPO_ROOT.glob("*/*/index.html")):
        # Same skip as the page enumeration in main(): node_modules/ is
        # gitignored dev tooling (bs-snippet-injector ships an index.html)
        # and never deploys, so it can't be an orphan page.
        if any(part in (".git", "node_modules") for part in path.parts):
            continue
        parent = path.parent.parent.name + "/"
        d = parent + path.parent.name + "/"
        if parent == "tag/":
            continue
        failures.append(f"/{d} exists at depth 2 but is not reachable (only tag/<slug>/ is allowed there)")
    return failures


# Local CSS/JS assets that get cache-busted with a `?v=N` query string.
# tweetfeed.css and index.css bump together (render_shell.py --bump-css), so
# they are tracked as one group; every other asset stands on its own.
#
# Extended 2026-08-19: this used to hardcode just those two filenames.
# js/utils.js turned up referenced on 58 pages with NO ?v= at all (one
# straggler carried ?v=2) - a real edit to that file would never have
# reached anyone's warm cache, and the check as written had no way to catch
# it because it only ever looked at tweetfeed.css/index.css.
# Since 2026-10-28 the pages link the minified builds (scripts/build_css.py).
CSS_BUST_GROUP = frozenset({"tweetfeed.min.css", "index.min.css"})

# Matches a same-repo css/ or js/ asset reference: href="…" or src="…" whose
# path is a chain of "../" (or the 404.html stage prefix) followed directly
# by "css/<file>" or "js/<file>", optionally with "?v=N". No wildcard skip
# between the anchor and "css/"/"js/", so this does not match vendor/ or
# js/demo/ paths (e.g. "../vendor/bootstrap/js/bootstrap.bundle.min.js" or
# "../js/demo/datatables-demo.js") - those have another directory name
# between the leading "../" run and the "js/" segment, or another "/" inside
# the filename slot, and either breaks the match.
ASSET_REF_RE = re.compile(
    r'(?:href|src)="'
    r'(?:\.\./)*(?:/tweetfeed-stage/)?'
    r'(?:css|js)/'
    r'([\w.-]+\.(?:css|js))'
    r'(?:\?v=(\d+))?'
    r'"'
)


def check_cachebust_uniform() -> list[str]:
    """Every local CSS/JS asset that carries a ?v=N ANYWHERE must carry the
    SAME N everywhere, and never show up unversioned once it has started
    being versioned at all.

    With 107+ files across two repos a partial bump is the single most
    likely mechanical failure, and its symptom (new markup + cached old
    asset) is exactly the unstyled-CTA bug documented in
    check_stylesheet_present. Assets are discovered rather than hardcoded so
    this covers "todo asset local versionable" per the 2026-08-19 audit, not
    just the CSS pair: tweetfeed.css and index.css are one group because
    render_shell.py --bump-css always moves them together; every other
    local css/js file (table.css, utils.js, ...) is its own group. An asset
    nobody has started versioning yet (tooltip.css, config.js, the vendored
    sb-admin-2 files) is not this check's problem - only a group with at
    least one ?v= reference somewhere gets enforced, so adopting
    cache-busting for a new asset is opt-in, never a drive-by fix forced
    onto unrelated files that never asked for it."""
    targets = [REPO_ROOT / p for p in all_html_pages()]
    targets += sorted((REPO_ROOT / "scripts" / "templates").glob("*.j2"))

    refs: dict[str, list[tuple[str, str]]] = {}  # group -> [(version, file), ...]
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for m in ASSET_REF_RE.finditer(text):
            filename, version = m.group(1), m.group(2)
            group = "tweetfeed.min.css+index.min.css" if filename in CSS_BUST_GROUP else filename
            refs.setdefault(group, []).append((version or "(none)", str(path.relative_to(REPO_ROOT))))

    failures: list[str] = []
    for group, entries in sorted(refs.items()):
        versions = {v for v, _ in entries}
        if versions == {"(none)"}:
            continue  # nobody has started versioning this asset - not our problem
        if len(versions) <= 1:
            continue
        by_version: dict[str, list[str]] = {}
        for v, f in entries:
            by_version.setdefault(v, []).append(f)
        out = [f"{group} cache-bust is not uniform:"]
        for v, files in sorted(by_version.items()):
            out.append(f"        ?v={v}: {len(files)} file(s), e.g. {files[:3]}")
        failures.append("\n".join(out))
    return failures


def check_templates_include_shell() -> list[str]:
    """The Jinja templates must pull the shell in, never inline a copy.

    The 2026-06-28 d-md-block fix regressed the very next morning because only
    the rendered pages were patched and the daily regen re-stamped the old
    shell from the templates."""
    failures: list[str] = []
    tpl_dir = REPO_ROOT / "scripts" / "templates"
    for tpl in sorted(tpl_dir.glob("*.j2")):
        if tpl.name.startswith("_"):
            continue
        text = tpl.read_text(encoding="utf-8")
        for inc in ("{{ shell_nav }}", "{{ shell_footer }}"):
            if inc not in text:
                failures.append(f"scripts/templates/{tpl.name}: missing {inc}")
        if DESKTOP_NAV_RE.search(text) or DESKTOP_FOOTER_RE.search(text):
            failures.append(
                f"scripts/templates/{tpl.name}: still inlines a copy of the shell"
            )
    return failures


def check_feedback_cta(pages: list[str]) -> list[str]:
    """Every page must expose a one-click Feedback CTA in the nav, styled as
    a button (btn-tf), pointing straight at the feedback issue template.
    Added 2026-08-01: the only feedback entry point used to be a plain-text
    footer link to the GitHub issue chooser, which forced a second click
    (pick a template) before a user could write anything."""
    failures: list[str] = []
    btn_re = re.compile(
        r'class="[^"]*\bbtn-tf\b[^"]*"[^>]*href="' + re.escape(FEEDBACK_URL)
        + r'"|href="' + re.escape(FEEDBACK_URL) + r'"[^>]*class="[^"]*\bbtn-tf\b[^"]*"'
    )
    for p in pages:
        html = read(p)
        if FEEDBACK_URL not in html:
            failures.append(f"{p}: missing feedback CTA (expected an href to {FEEDBACK_URL})")
        elif not btn_re.search(html):
            failures.append(f"{p}: feedback link present but not styled as a button (missing btn-tf)")
    return failures


def check_no_chooser_link(pages: list[str]) -> list[str]:
    """Regression guard for the 2026-08-01 feedback CTA change: nothing
    should link to the GitHub issue chooser anymore, on any page - it forces
    an extra click (pick a template) before a user can write feedback."""
    failures: list[str] = []
    for p in pages:
        if CHOOSER_URL_FRAGMENT in read(p):
            failures.append(f"{p}: still links to the issue chooser ({CHOOSER_URL_FRAGMENT})")
    return failures


# Regression guard (2026-09-12): raw.githubusercontent.com must never be the
# target of a JS-initiated fetch (getJSON/ajax/fetch/safeGet). Every such
# fetch site-wide has an api.tweetfeed.live route (ETag, max-age=300) and the
# raw host has no cache story for browsers. TweetFeed.dataUrl(...) builds,
# JSON-LD DataDownload metadata and human-facing <a href> links are exempt:
# they do not originate a browser fetch call.
RAW_GH_FETCH_RE = re.compile(
    r"(?:\$\.getJSON|\$\.ajax|\bfetch\(|TweetFeed\.safeGet\()"
    r"\s*\(?\s*['\"]https://raw\.githubusercontent\.com"
)


def check_no_raw_gh_fetch(pages: list[str]) -> list[str]:
    """No JS fetch call may hit raw.githubusercontent.com directly."""
    failures: list[str] = []
    for p in pages:
        text = read(p)
        for m in RAW_GH_FETCH_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            failures.append(f"{p}:{line}: JS fetch targets raw.githubusercontent.com directly")
    return failures


# A <link> to a CSS source instead of its build (scripts/build_css.py).
SOURCE_CSS_LINK_RE = re.compile(r'href="[^"]*css/(tweetfeed|index|table)\.css(?:\?v=\d+)?"')


def check_stylesheet_present(pages: list[str]) -> list[str]:
    """Every page must link the shared css/tweetfeed.min.css. tos/index.html
    shipped without it and its nav CTA rendered as unstyled black text -
    check_feedback_cta asserts the CTA markup exists, not that the stylesheet
    which dresses it actually loads. Substring match covers ../css/,
    ../../css/ and 404.html's /tweetfeed-stage/css/ form. Since 2026-10-28
    no page may link a source sheet (css/tweetfeed.css, index.css,
    table.css): the pages load the .min.css builds."""
    failures: list[str] = []
    for p in pages:
        text = read(p)
        if "css/tweetfeed.min.css" not in text:
            failures.append(f"{p}: missing css/tweetfeed.min.css <link>")
        for m in SOURCE_CSS_LINK_RE.finditer(text):
            failures.append(f"{p}: links the source css/{m.group(1)}.css, link css/{m.group(1)}.min.css")
    return failures


def check_css_builds_fresh() -> list[str]:
    """css/<name>.min.css must be exactly what scripts/build_css.py makes from
    css/<name>.css, so an edit to a source sheet that skipped the build
    fails here instead of never reaching the site."""
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import build_css

    failures: list[str] = []
    for name in build_css.SOURCES:
        out = build_css.min_path(name)
        rel = out.relative_to(REPO_ROOT)
        if not out.exists():
            failures.append(f"{rel}: missing, run python3 scripts/build_css.py")
        elif out.read_text(encoding="utf-8") != build_css.built(name):
            failures.append(f"{rel}: stale vs css/{name}, run python3 scripts/build_css.py")
    return failures


def check_meta_description_length(pages: list[str]) -> list[str]:
    """Meta description should be 80-160 chars (Google snippet limit ~155-160).
    Shorter than 80 leaves SEO real estate on the table; longer than 160
    truncates in SERPs.  Caught by audit 2026-05-02 — 7 pages over 160."""
    desc_re = re.compile(r'<meta name="description" content="([^"]*)"')
    failures: list[str] = []
    for p in pages:
        m = desc_re.search(read(p))
        if not m:
            failures.append(f"{p}: missing <meta name='description'>")
            continue
        n = len(m.group(1))
        if n > 160:
            failures.append(f"{p}: meta description too long ({n} chars; trim to <=160)")
        elif n < 80:
            failures.append(f"{p}: meta description too short ({n} chars; expand to >=80)")
    return failures


def check_single_h1(pages: list[str]) -> list[str]:
    """Each page should have exactly one <h1>.  Multiple h1s dilute the page-
    level topic signal; zero leaves the page without a primary heading."""
    h1_re = re.compile(r'<h1\b', re.IGNORECASE)
    failures: list[str] = []
    for p in pages:
        n = len(h1_re.findall(read(p)))
        if n != 1:
            failures.append(f"{p}: expected exactly 1 <h1>, found {n}")
    return failures


def check_duplicate_ids(pages: list[str]) -> list[str]:
    """Every id="..." on a page must be unique - duplicate ids break
    getElementById/jQuery id selectors, which silently resolve to only the
    first match and leave any duplicate untouched. Caught trends/index.html
    shipping a second, empty <p id="trendsGeneratedLine"> glued onto the
    freshness comment (2026-09-02): $('#trendsGeneratedLine') only ever
    reached the first element, so prod painted a stray empty paragraph."""
    # (?<![-\w]) and not \b: `\bid="` matches INSIDE `data-website-id="`,
    # because the hyphen before it is a word boundary. That would fold the
    # Umami site id into the id namespace of every page.
    id_re = re.compile(r'(?<![-\w])id="([^"]+)"')
    failures: list[str] = []
    for p in pages:
        counts: dict[str, int] = {}
        for m in id_re.finditer(read(p)):
            counts[m.group(1)] = counts.get(m.group(1), 0) + 1
        for i, n in sorted(counts.items()):
            if n > 1:
                failures.append(f"{p}: id \"{i}\" appears {n} times")
    return failures


LDJSON_BLOCK_RE = re.compile(
    r'<script type="application/ld\+json">(.*?)</script>', re.S
)


def _jsonld_nodes(text: str) -> list[dict]:
    """Every JSON-LD node on a page: top-level objects, list items, and
    anything nested under an "@graph" array (index.html's structured data is
    one script block with Organization/Person/WebSite/Dataset all inside a
    single @graph). A block that fails to parse is skipped, not raised - a
    concurrently-edited page with momentarily invalid JSON-LD is the other
    batches' problem (COMMON.md has them verify their own touched pages),
    not a reason to crash every check that follows in this run."""
    nodes: list[dict] = []
    for block in LDJSON_BLOCK_RE.findall(text):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            candidates = data.get("@graph", [data])
        elif isinstance(data, list):
            candidates = data
        else:
            continue
        nodes.extend(c for c in candidates if isinstance(c, dict))
    return nodes


def _nodes_of_type(nodes: list[dict], type_name: str) -> list[dict]:
    return [n for n in nodes if n.get("@type") == type_name]


def check_jsonld_valid(pages: list[str]) -> list[str]:
    """Every <script type="application/ld+json"> block on every page must be
    valid JSON - the one P0-class SEO defect this site could ship (a broken
    JSON-LD block makes Google silently drop ALL structured data on that
    page - FAQ/Dataset/Organization included - with no visible symptom on
    the rendered page itself). _jsonld_nodes() above deliberately SKIPS a
    block that fails to parse, so one broken page can't crash every
    downstream check that reads JSON-LD in the same run; this check is what
    turns that skip into a reported failure instead of silence. Runs before
    check_faq_parity/check_dataset_jsonld_freshness_fields (registration
    order below) so a parse error is reported as itself, not misread by
    them as a missing FAQ or Dataset block."""
    failures: list[str] = []
    for p in pages:
        text = read(p)
        for i, block in enumerate(LDJSON_BLOCK_RE.findall(text), start=1):
            try:
                json.loads(block)
            except json.JSONDecodeError as e:
                failures.append(
                    f"{p}: ld+json block #{i} is invalid JSON at line {e.lineno} column {e.colno}: {e.msg}"
                )
    return failures


FAQ_SECTION_RE = re.compile(
    r'<section\b[^>]*\bclass="[^"]*\bfaq-section\b[^"]*"[^>]*>', re.I
)
FAQ_SUMMARY_RE = re.compile(r"<summary>(.*?)</summary>", re.S)


def _norm_faq_text(s: str) -> str:
    """html.unescape BEFORE stripping tags, then strip anything matching
    `<[^>]+>` - applied identically to the JSON-LD side and the HTML side, so
    a literal placeholder like `<local-file>` (typed as text, unescaped from
    `&lt;local-file&gt;` in the HTML source) is dropped from BOTH sides the
    same way instead of surviving in the JSON copy but vanishing from the
    HTML copy (or vice versa), which would read as a false content mismatch
    rather than the placeholder it actually is."""
    s = html.unescape(s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # Tag-to-space substitution above leaves a spurious space when a tag
    # boundary sits directly against punctuation (e.g. "<code>x</code>."
    # -> "x ."); collapse that back to natural prose spacing on both sides
    # of the comparison so acceptedAnswer.text can read normally instead of
    # baking in this normalization artifact.
    s = re.sub(r"\s+([.,;:!?)\]])", r"\1", s)
    s = re.sub(r"([(\[])\s+", r"\1", s)
    return s


def check_faq_parity(pages: list[str]) -> list[str]:
    """For every page carrying a FAQPage JSON-LD block, the SET of
    mainEntity[].name must equal the SET of <summary> texts inside its
    <section class="faq-section">, and every acceptedAnswer.text must be a
    substring of that section's tag-stripped visible text - added 2026-09-06
    after an SEO audit found JSON-LD and visible copy silently diverging
    (about/index.html's third answer was rewritten in the JSON-LD but not in
    the <details> body). Scoped to the faq-section element specifically:
    the docs sidebar ships unrelated <details> elements outside it, and an
    unscoped <summary> scan would pull those into the comparison."""
    failures: list[str] = []
    for p in pages:
        text = read(p)
        faqs = _nodes_of_type(_jsonld_nodes(text), "FAQPage")
        if not faqs:
            continue

        m = FAQ_SECTION_RE.search(text)
        if not m:
            failures.append(f'{p}: has FAQPage JSON-LD but no <section class="faq-section"> found')
            continue
        try:
            end = close_element(text, m.start(), "section")
        except ValueError:
            failures.append(f"{p}: <section class=\"faq-section\"> is not a balanced element")
            continue
        section_html = text[m.start():end]
        visible_names = {_norm_faq_text(s) for s in FAQ_SUMMARY_RE.findall(section_html)}
        visible_text = _norm_faq_text(section_html)

        for faq in faqs:
            questions = faq.get("mainEntity", [])
            json_names = {_norm_faq_text(q.get("name", "")) for q in questions}
            if json_names != visible_names:
                only_json = sorted(json_names - visible_names)
                only_html = sorted(visible_names - json_names)
                first = (only_json or only_html)[0]
                failures.append(
                    f"{p}: FAQ question set mismatch (first diff: {first!r}); "
                    f"JSON-LD-only={only_json or 'none'}, faq-section-only={only_html or 'none'}"
                )
                continue
            for q in questions:
                answer = q.get("acceptedAnswer", {}).get("text", "")
                answer_norm = _norm_faq_text(answer)
                if answer_norm and answer_norm not in visible_text:
                    failures.append(
                        f"{p}: acceptedAnswer for {q.get('name')!r} not found verbatim in "
                        f"faq-section visible text (JSON-LD says: {answer_norm[:100]!r}...)"
                    )
                    break
    return failures


# Files describing the /v1/campaigns machine-facing contract (schema +
# discovery docs). Kept in sync by hand - added 2026-08-16 after the
# 2026-08-13 window change (7d -> 30d) shipped in the API but left these
# stale.
MACHINE_SURFACE_FILES = [
    "openapi.yaml",
    ".well-known/mcp/server-card.json",
    ".well-known/agent-skills/index.json",
    ".well-known/agent-skills/tweetfeed-ioc-lookup/SKILL.md",
    ".well-known/agent-skills/tweetfeed-iocs/SKILL.md",
    "AGENTS.md",
    "llms.txt",
    "llms-full.txt",
]


# Fields campaigns/index.html actually reads off a Campaign object (grep the
# page's JS for `c.<field>`/`c['<field>']` before trusting this list - it is
# hand-maintained, not derived). Added 2026-08-23 alongside the honesty-label
# batch (member_cluster_ids/anchors render the "merged from N pre-clusters"
# and evidence blocks; targeted_sector/targeted_country render in the
# apparent-target chip/line) so the openapi Campaign schema can never again
# document less than the page consumes.
CAMPAIGN_PAGE_FIELDS = (
    "id", "name", "context", "confidence", "targeted_brand", "targeted_sector",
    "targeted_country", "ttps", "first_seen", "last_seen", "ioc_count", "ioc_count_1d",
    "ioc_count_7d", "ioc_count_30d", "types", "tags", "reporters", "iocs",
    "member_cluster_ids", "anchors",
    # Added 2026-08-29 for the accordion-list redesign: all five are OPTIONAL
    # (build-time ASN join / enrichment rollups), absent from every campaign
    # in the live payload as of this date, and every read on the page is
    # behind a presence check - see campaigns/index.html's renderAct/
    # renderFamiliesRow/renderInfra.
    "activity", "enriched_count", "threat_types", "families", "infra",
)

# Fields the same page reads off each sampled Ioc object inside a campaign
# (c.iocs[i].<field>) - same freshness caveat as CAMPAIGN_PAGE_FIELDS above.
IOC_PAGE_FIELDS = (
    "date", "user", "type", "value", "tags", "tweet",
    # Added 2026-08-29: optional per-IOC enrichment mirrors of GET /v1/ioc's
    # `ai`/`net` objects, same presence-check discipline as the campaign
    # fields above.
    "ai", "net",
)


def check_machine_surfaces(pages: list[str]) -> list[str]:
    """The /v1/campaigns contract must stay in sync across openapi.yaml and
    the machine-facing discovery docs: (1) the Campaigns `window` enum must
    be exactly `month` (it was `week` before 2026-08-13); (2) the Campaign
    schema must document every field campaigns/index.html actually consumes
    (CAMPAIGN_PAGE_FIELDS), and the Ioc schema every field it reads off a
    sampled campaign IOC (IOC_PAGE_FIELDS) - added 2026-08-23 after
    targeted_sector/targeted_country/tweet shipped on the page ahead of the
    schema; (3) no campaign-related line may still claim a 7-day window -
    scoped to lines mentioning 'campaign' so the legitimate 7-day /v1/week
    endpoint docs are left alone. Offline, regex/line-scan based (no yaml
    import, matching the rest of this file - openapi.yaml is not valid
    enough JSON to abuse a JSON parser on, and a real YAML parser is not a
    stdlib dep)."""
    del pages  # fixed file set, not MAIN_PAGES
    failures: list[str] = []
    openapi = read("openapi.yaml")

    window_m = re.search(
        r"enum:\s*\[([^\]]*)\]\s*\n\s*description:\s*Source window for clustering",
        openapi,
    )
    if not window_m or [w.strip() for w in window_m.group(1).split(",")] != ["month"]:
        found = window_m.group(1) if window_m else "(anchor not found)"
        failures.append(f"openapi.yaml: Campaigns `window` enum is not exactly [month] (found: [{found}])")

    idx = openapi.find("\n    Campaign:\n")
    campaign_schema = openapi[idx:] if idx != -1 else ""
    for field in CAMPAIGN_PAGE_FIELDS:
        if not re.search(rf"^        {field}:", campaign_schema, re.MULTILINE):
            failures.append(f"openapi.yaml: Campaign schema missing `{field}` property (consumed by campaigns/index.html)")

    ioc_idx = openapi.find("\n    Ioc:\n")
    # Bounded to the next schema key (IocRecord immediately follows Ioc in
    # openapi.yaml) - unlike campaign_schema above, Ioc is NOT the last
    # schema in the file, and IocRecord/IocLookupResult both redeclare
    # `type`/`value`/`tags`, so an unbounded slice would let a field missing
    # from Ioc itself pass by matching one of those instead.
    ioc_end = openapi.find("\n    IocRecord:\n")
    ioc_schema = openapi[ioc_idx:ioc_end] if ioc_idx != -1 and ioc_end != -1 else ""
    for field in IOC_PAGE_FIELDS:
        if not re.search(rf"^        {field}:", ioc_schema, re.MULTILINE):
            failures.append(f"openapi.yaml: Ioc schema missing `{field}` property (consumed by campaigns/index.html sample IOCs)")

    seven_day_re = re.compile(r"7[- ]day", re.IGNORECASE)
    for name in MACHINE_SURFACE_FILES:
        for i, line in enumerate(read(name).splitlines(), start=1):
            if "campaign" in line.lower() and seven_day_re.search(line):
                failures.append(f"{name}:{i}: still claims a 7-day window: {line.strip()}")

    return failures


# Trigger substrings for anything that documents the /v1/ioc single-value
# lookup (path, MCP tool name, skill slug, or schema name).
IOC_LOOKUP_TRIGGERS = ("/v1/ioc", "enrich_ioc", "ioc-lookup", "IocLookupResult")


def check_ioc_archive_surfaces(pages: list[str]) -> list[str]:
    """The /v1/ioc archive block (added 2026-08-23: an additive `archive`
    field on IocLookupResult covering everything published before the
    365-day window, back to `first_date` in TweetFeed/archive/meta.json)
    must be documented everywhere the live 365-day lookup is documented,
    and the old "365 days is a hard ceiling" claim must not survive
    anywhere. Sibling to check_machine_surfaces (which stays scoped to
    /v1/campaigns per its own docstring - do not widen that one instead of
    adding this). Offline, regex/line-scan based (no yaml import), same
    style as the rest of this file.

    The archive-mention check (b below) is file-level, not same-line: a
    pretty-printed JSON manifest (index.json) splits `name`/`url` and
    `description` across separate lines, so requiring the trigger and the
    word `archive` on one physical line would false-fail there. What
    matters is that a file which talks about /v1/ioc at all also talks
    about archive somewhere."""
    del pages  # fixed file set, not MAIN_PAGES
    failures: list[str] = []
    openapi = read("openapi.yaml")

    # (a) IocLookupResult schema has an `archive` property, and the file
    # carries the literal archive-window string.
    m = re.search(
        r"\n    IocLookupResult:\n(.*?)(?=\n    [A-Za-z_][A-Za-z0-9_]*:\n)",
        openapi,
        re.DOTALL,
    )
    lookup_schema = m.group(1) if m else ""
    if not m or "archive:" not in lookup_schema:
        failures.append("openapi.yaml: IocLookupResult schema is missing an `archive` property")
    if "pre-365d" not in openapi:
        failures.append("openapi.yaml: missing the literal `pre-365d` archive window string")

    # (b) Any machine-surface file that documents the ioc-lookup surface at
    # all must also mention `archive` somewhere in the same file.
    for name in MACHINE_SURFACE_FILES:
        text = read(name)
        if any(t in text for t in IOC_LOOKUP_TRIGGERS) and "archive" not in text:
            failures.append(f"{name}: documents the /v1/ioc lookup surface but never mentions `archive`")

    # (c) The retired "365 days is a hard ceiling" claim must be gone.
    for name in MACHINE_SURFACE_FILES:
        for i, line in enumerate(read(name).splitlines(), start=1):
            if "values older than that return" in line:
                failures.append(f"{name}:{i}: retired 365-day-ceiling claim still present: {line.strip()}")

    return failures


# Files that genuinely ENUMERATE the REST surface (a route list a human or
# agent would read to discover what exists), as opposed to files that only
# mention one endpoint in passing. Deliberately NOT the same set as
# MACHINE_SURFACE_FILES - added 2026-09-05 alongside /v1/status and
# /v1/manifest, after checking each candidate file by hand (see the task
# report for the read-and-decide trail):
#   - .well-known/mcp/server-card.json documents MCP TOOLS (a different
#     abstraction over the same data), not a literal REST path list -
#     forcing every /v1/... path into its tool descriptions would fight
#     the file's own design rather than fix a real gap.
#   - .well-known/agent-skills/index.json and the individual SKILL.md files
#     are single-capability deep-dives (one endpoint each), not general
#     endpoint enumerations - there is no "every route should be mentioned
#     here" invariant to check on any one of them.
API_SURFACE_FILES = [
    "AGENTS.md",
    "llms.txt",
    "llms-full.txt",
]

# Matches a literal path key at the top level of `paths:` in openapi.yaml,
# e.g. "  /v1/counts:" - two-space indent, ends the line right after the
# colon (the nested `get:` etc. sit on following lines, more indented).
API_PATH_KEY_RE = re.compile(r"^  (/v1/\S*):$", re.MULTILINE)


def check_api_surface_parity(pages: list[str]) -> list[str]:
    """One direction only: openapi.yaml is the source of truth, and every
    /v1/... path documented there must also be mentioned (as a substring)
    in every file in API_SURFACE_FILES - added 2026-09-05 alongside
    /v1/status and /v1/manifest, so a route that ships in the spec but
    never reaches the discovery docs cannot go unnoticed.

    This does NOT check the reverse. Removing a path from openapi.yaml
    does not make this check fail - the requirement it would have checked
    disappears along with the path key, since requirements are extracted
    FROM openapi.yaml on every run (reproduced by hand: deleting
    `/v1/manifest`'s path item yields 0 failures here). Nor does it flag a
    doc that name-drops a route the spec doesn't have. The regression test
    that IS valid - removing a path's mention from one of the
    API_SURFACE_FILES while leaving it in openapi.yaml - was run once by
    hand and reverted (see the task report).

    Path templates (a key containing `{`) are reduced to their literal
    prefix before the first `{`, with any trailing `/` stripped - e.g.
    `/v1/since/{datetime}` -> `/v1/since`, `/v1/ioc/{value}` -> `/v1/ioc`.
    The trailing-slash strip specifically matters for `/v1/ioc/{value}`:
    every doc describes that same logical endpoint via its query-string
    sibling (`/v1/ioc?value=...`), never the `/{value}` path form, so
    requiring the slash would fail on pre-existing, correct documentation
    that predates this check. `/v1/{time}` and its filtered variants all
    reduce to the same generic `/v1` prefix, which is present everywhere
    that mentions any `/v1/...` route at all - a trivial pass, not a hole
    in the check."""
    del pages  # fixed file set, not MAIN_PAGES
    failures: list[str] = []
    openapi = read("openapi.yaml")

    requirements: set[str] = set()
    for path in API_PATH_KEY_RE.findall(openapi):
        if "{" in path:
            path = path.split("{", 1)[0].rstrip("/")
        if path:
            requirements.add(path)

    for name in API_SURFACE_FILES:
        text = read(name)
        for req in sorted(requirements):
            if req not in text:
                failures.append(f"{name}: does not mention `{req}` (documented as a path in openapi.yaml)")

    return failures


# ─────────────────────────────────────────────────────────────────────────────
# Enumeration/parity gates (added 2026-09-06 after an SEO audit found 5-6
# agent-facing surfaces quoting stale counts - blocklists 10 vs 16, MCP tools
# 10 vs 13, tag pages 22 vs 25, taxonomy 92 vs 93, hunt recipes 29 vs 30 -
# while every existing check above kept printing "All checks passed": they
# gate paths and byte lengths, never counts or enumerations. Each check below
# reads an in-repo source of truth and asserts every discovery doc agrees,
# both on WHAT is listed and on any literal "N things" count phrase.
# ─────────────────────────────────────────────────────────────────────────────

# Files that enumerate the downloadable blocklist files for a human or agent.
BLOCKLIST_ENUMERATION_FILES = [
    "AGENTS.md",
    "llms.txt",
    "llms-full.txt",
    "feeds/index.html",
    "blocklists/index.html",
    "api/index.html",
    ".well-known/agent-skills/tweetfeed-blocklists/SKILL.md",
]

# Matches a literal "N blocklist(s)/pre-rendered/ready-made/format(s)" count
# claim. The negative lookbehind excludes a digit that is part of a bigger
# number or a dotted sequence - without it, `dnsmasq.txt`'s own
# `address=/domain/0.0.0.0 format` example (0.0.0.0 followed by "format")
# reads as a false "0 format" claim on every run.
BLOCKLIST_COUNT_RE = re.compile(
    r"(?<![\d.])(\d+)\s+(?:blocklists?|pre-rendered|ready-made|formats?)\b",
    re.IGNORECASE,
)

# AGENTS.md and llms-full.txt name all 16 formats in one shell-style brace
# path (`.../v1/blocklist/{domains,hosts,...,nrd-domains}.txt`) rather than
# spelling out `domains.txt`, `hosts.txt`, etc. one by one - so no
# `<name>.txt` substring exists there even though every format IS listed.
# Fix round 1 (2026-09-06): expand every such `{a,b,c}.txt` into
# `a.txt b.txt c.txt` before searching.
BRACE_LIST_RE = re.compile(r"\{([^{}]+)\}(\.txt)")


def _expand_brace_lists(text: str) -> str:
    extra = []
    for members, suffix in BRACE_LIST_RE.findall(text):
        for member in members.split(","):
            extra.append(member.strip() + suffix)
    return text + " " + " ".join(extra) if extra else text


def _mentions_blocklist_file(text: str, filename: str) -> bool:
    """True if `filename` (e.g. "domains.txt") appears literally, or its
    bare stem appears delimited on both sides by a character that is not
    [A-Za-z0-9-] - e.g. a table cell or heading naming just "domains" with
    no extension. The delimiter requirement is what keeps a bare-stem match
    from firing on a DIFFERENT enum entry that merely contains this stem as
    a substring: `domains` does not match inside `domains-corroborated` or
    `nrd-domains` (hyphen is in the excluded class), nor does `ips` match
    inside `wazuh-ips`."""
    if filename in text:
        return True
    stem = filename.rsplit(".", 1)[0]
    return re.search(rf"(?<![A-Za-z0-9-]){re.escape(stem)}(?![A-Za-z0-9-])", text) is not None


def check_blocklist_enumeration() -> list[str]:
    """Source of truth: the `BlocklistFile` path-parameter enum in
    openapi.yaml - the literal list of `{file}` values `/v1/blocklist/{file}`
    accepts. Every filename in it must be named in every file that documents
    the blocklists surface, and no such file may claim a total blocklist/
    format count that disagrees with the enum's length."""
    failures: list[str] = []
    try:
        openapi = yaml.safe_load(read("openapi.yaml"))
        enum = openapi["components"]["parameters"]["BlocklistFile"]["schema"]["enum"]
    except (KeyError, TypeError) as e:
        return [f"openapi.yaml: could not resolve components.parameters.BlocklistFile.schema.enum ({e})"]
    if not enum:
        return ["openapi.yaml: BlocklistFile enum is empty"]
    count = len(enum)

    for name in BLOCKLIST_ENUMERATION_FILES:
        text = _expand_brace_lists(read(name))
        for filename in enum:
            if not _mentions_blocklist_file(text, filename):
                failures.append(
                    f"{name}: missing blocklist filename `{filename}` "
                    f"(openapi.yaml BlocklistFile enum has {count} entries)"
                )
        for m in BLOCKLIST_COUNT_RE.finditer(text):
            n = int(m.group(1))
            if n != count:
                failures.append(
                    f"{name}: claims \"{m.group(0)}\" but the BlocklistFile enum has {count} entries"
                )
    return failures


# Files that document the MCP tool surface for a human or agent (as opposed
# to .well-known/agent-skills/*, which are single-capability deep-dives with
# no "every tool should be named here" invariant).
MCP_TOOL_PARITY_FILES = [
    "AGENTS.md",
    "llms.txt",
    "llms-full.txt",
    "hunt/index.html",
    "agents/index.html",
    "agent-setup/prompt.md",
]

# Spelled-out numbers ten..twenty, seen in prose ("Thirteen tools: ...").
NUMBER_WORDS = {
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20,
}

MCP_TOOL_COUNT_RE = re.compile(
    r"(?<![\w.])(\d+|" + "|".join(NUMBER_WORDS) + r")\s+(?:mcp\s+)?tools\b",
    re.IGNORECASE,
)


def check_mcp_tool_parity() -> list[str]:
    """Source of truth: the tool names in .well-known/mcp/server-card.json.
    Every tool name must appear in every discovery doc that enumerates the
    MCP surface, and no file in that set (or openapi.yaml, which describes
    the server but is not itself a tool-name enumeration) may claim a tool
    count that disagrees - this catches both a name silently dropped from a
    doc and a stale "N tools" figure like openapi.yaml's "10 tools" comment
    that survived the 2026-09 MCP additions."""
    failures: list[str] = []
    card = json.loads(read(".well-known/mcp/server-card.json"))
    tools = [t["name"] for t in card.get("tools", []) if t.get("name")]
    if not tools:
        return [".well-known/mcp/server-card.json: no tools listed"]
    count = len(tools)

    for name in MCP_TOOL_PARITY_FILES:
        text = read(name)
        for tool in tools:
            if tool not in text:
                failures.append(
                    f"{name}: missing MCP tool name `{tool}` (server-card.json lists {count} tools)"
                )

    for name in MCP_TOOL_PARITY_FILES + ["openapi.yaml"]:
        text = read(name)
        for m in MCP_TOOL_COUNT_RE.finditer(text):
            token = m.group(1).lower()
            n = NUMBER_WORDS.get(token, None)
            n = int(token) if n is None else n
            if n != count:
                failures.append(
                    f"{name}: claims \"{m.group(0)}\" but server-card.json lists {count} tools"
                )
    return failures


# Contents API, not raw.githubusercontent.com: the raw CDN keeps serving the
# previous README for ~5 min after a push (query strings do not bust it), so
# the check flapped right after the 2026-11-16 fix. 60 unauthenticated
# requests/h per IP is plenty for a pre-commit check; a 403 = SKIP.
DATA_README_URL = "https://api.github.com/repos/0xDanielLopez/TweetFeed/contents/README.md"
# "/v1/{today,week,month,year}[/filter]": a filter promise on the year window,
# which takes none (it 302s to the unfiltered year.csv).
YEAR_FILTER_CLAIM_RE = re.compile(r"\{[^}]*\byear\b[^}]*\}\s*\[/filter", re.IGNORECASE)


def check_data_readme_claims() -> list[str]:
    """TF-C8 (2026-11-16): the data repo README (0xDanielLopez/TweetFeed) is
    the most visited description of the API and MCP, but it is not in this
    repo: it lives only in the droplet's data tree and run-prod.sh pushes it.
    It said "13 tools" (missing get_feed_status) and promised filters on
    /v1/year for weeks without any check noticing. Same rules as
    check_mcp_tool_parity (every server-card tool name, no stale "N tools")
    plus no filter promise on the year window. Fetched live from the GitHub
    contents API; offline or rate-limited = SKIP."""
    card = json.loads(read(".well-known/mcp/server-card.json"))
    tools = [t["name"] for t in card.get("tools", []) if t.get("name")]
    count = len(tools)
    try:
        req = urllib.request.Request(
            DATA_README_URL,
            headers={"User-Agent": "tweetfeed-consistency-check",
                     "Accept": "application/vnd.github.raw"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception as e:
        print(f"SKIP (offline): data repo README unreachable ({e})", file=sys.stderr)
        return []
    name = "0xDanielLopez/TweetFeed README.md"
    failures = [
        f"{name}: missing MCP tool name `{tool}` (server-card.json lists {count} tools)"
        for tool in tools if tool not in text
    ]
    for m in MCP_TOOL_COUNT_RE.finditer(text):
        token = m.group(1).lower()
        n = NUMBER_WORDS.get(token, None)
        n = int(token) if n is None else n
        if n != count:
            failures.append(f"{name}: claims \"{m.group(0)}\" but server-card.json lists {count} tools")
    for m in YEAR_FILTER_CLAIM_RE.finditer(text):
        failures.append(f"{name}: promises filters on the year window (\"{m.group(0)}\"); /v1/year takes none")
    return failures


# "N curated tag landing pages" / "N per-tag landing pages" - the two
# phrasings seen across the site for the tag-hub page count.
TAG_PAGE_COUNT_RE = re.compile(
    r"\b(\d+)\s+(?:curated|per-tag)\b[^.<]{0,40}(?:landing )?pages?",
    re.IGNORECASE,
)


def check_tag_page_count() -> list[str]:
    """Source of truth: the number of entries in scripts/tag_metadata.yaml
    (one per rendered tag/<slug>/ page). Scans every HTML page site-wide
    (excluding the tag pages themselves and 404.html, which never make this
    claim) plus the three machine-facing discovery docs. Added after
    ioc-types/index.html and llms-full.txt were caught quoting the pre-batch
    "22" instead of the current 25 tag pages."""
    tags = yaml.safe_load(read("scripts/tag_metadata.yaml"))
    count = len(tags["tags"])
    failures: list[str] = []

    pages = [p for p in all_html_pages() if not p.startswith("tag/") and p != "404.html"]
    for p in pages:
        for m in TAG_PAGE_COUNT_RE.finditer(read(p)):
            n = int(m.group(1))
            if n != count:
                failures.append(
                    f"{p}: claims \"{m.group(0)}\" but tag_metadata.yaml lists {count} tags"
                )

    for name in ("llms.txt", "llms-full.txt", "AGENTS.md"):
        for m in TAG_PAGE_COUNT_RE.finditer(read(name)):
            n = int(m.group(1))
            if n != count:
                failures.append(
                    f"{name}: claims \"{m.group(0)}\" but tag_metadata.yaml lists {count} tags"
                )
    return failures


# The backend's tags.yaml (the full IOC-tag taxonomy, distinct from the 25
# curated tag LANDING pages checked above) lives in the private backend repo,
# not in this one, so it cannot be read in CI. Mirrors
# ../backend/tweetfeed/resources/tags.yaml as of 2026-10-21 (95 tags) - bump
# this by hand (and the comment/date) whenever a tag is added or removed
# there, ideally in the same commit. The MCP server's tool descriptions
# (sibling mcp/ repo) state the same number: see MCP_TAG_COUNT_RE below.
TAXONOMY_TAG_COUNT = 95

TAXONOMY_TAG_COUNT_FILES = [
    "openapi.yaml",
    "llms.txt",
    "llms-full.txt",
    "AGENTS.md",
    "agents/index.html",
]

# Deliberately narrow: only phrases that state the SIZE of the full tag
# taxonomy ("taxonomy: N tags", "all N tags", "catalog of N tags", "N tags
# in ..."/"N tags exist"). Must NOT match "25 curated tag landing pages"
# (check_tag_page_count's job, and phrased as "tag landing pages" not
# "tags"), "top 10 tags" (a ranking, not the taxonomy size), or "Up to 3
# tags" (openapi.yaml's per-IOC tag-array maxItems, an unrelated cap).
TAXONOMY_TAG_COUNT_RE = re.compile(
    r"(?:taxonomy:\s*|\ball\s+|\bcatalog of\s+)(\d+)\s+tags\b"
    r"|\b(\d+)\s+tags\s+(?:exist\b|in\b)",
    re.IGNORECASE,
)

# The MCP server (its own repo, deployed as a separate Worker) repeats the
# taxonomy size in its tool descriptions ("N tags exist"). Nothing compared
# it against the taxonomy, and it went stale three times in four months
# (2026-07, 2026-09, 2026-10). Only the "N tags exist" phrasing is read
# there: that file is mostly prompt text, where a phrase like "top 5 tags
# in the last week" is a ranking, not the taxonomy size.
MCP_TAG_COUNT_RE = re.compile(r"\b(\d+)\s+tags\s+exist\b", re.IGNORECASE)


def check_taxonomy_tag_count() -> list[str]:
    """Source of truth: TAXONOMY_TAG_COUNT above (see its comment - the real
    source, ../backend/tweetfeed/resources/tags.yaml, is a private repo not
    checked out in CI). When that backend checkout IS present (a local run
    next to a sibling backend/ clone), also verifies the constant itself
    hasn't drifted from it. Same for a sibling mcp/ clone: when present, its
    tool descriptions must state the same number (skipped in CI, where the
    mcp repo is not checked out)."""
    failures: list[str] = []

    mcp_index = REPO_ROOT / ".." / "mcp" / "src" / "index.ts"
    if mcp_index.is_file():
        for m in MCP_TAG_COUNT_RE.finditer(mcp_index.read_text(encoding="utf-8")):
            if int(m.group(1)) != TAXONOMY_TAG_COUNT:
                failures.append(
                    f"../mcp/src/index.ts: matched \"{m.group(0)}\" but the taxonomy is "
                    f"{TAXONOMY_TAG_COUNT} tags (fix the tool descriptions in the mcp repo "
                    f"and deploy it; if that checkout is only behind its origin, pull it first)"
                )

    backend_tags = REPO_ROOT / ".." / "backend" / "tweetfeed" / "resources" / "tags.yaml"
    if backend_tags.is_file():
        real = yaml.safe_load(backend_tags.read_text(encoding="utf-8"))
        real_count = len(real.get("tags", []))
        if real_count != TAXONOMY_TAG_COUNT:
            failures.append(
                f"TAXONOMY_TAG_COUNT is {TAXONOMY_TAG_COUNT} but "
                f"../backend/tweetfeed/resources/tags.yaml has {real_count} tags "
                f"(update the constant + its comment in this file)"
            )

    skill_files = sorted(
        str(p.relative_to(REPO_ROOT))
        for p in (REPO_ROOT / ".well-known" / "agent-skills").glob("*/SKILL.md")
    )
    for name in TAXONOMY_TAG_COUNT_FILES + skill_files:
        for m in TAXONOMY_TAG_COUNT_RE.finditer(read(name)):
            n = int(m.group(1) or m.group(2))
            if n != TAXONOMY_TAG_COUNT:
                failures.append(
                    f"{name}: matched \"{m.group(0)}\" but the taxonomy is {TAXONOMY_TAG_COUNT} tags"
                )
    return failures


def check_agent_skill_digests() -> list[str]:
    """.well-known/agent-skills/index.json pins a sha256 digest per skill so a
    consumer can cache-validate a SKILL.md without re-fetching it. Nothing
    verified those pins actually matched the file on disk before this check -
    a forgotten re-pin after editing a SKILL.md is silent, and the /v1/ioc
    archive change (2026-08-23) touches two digests at once."""
    failures: list[str] = []
    manifest = json.loads(read(".well-known/agent-skills/index.json"))
    marker = "/.well-known/agent-skills/"
    for skill in manifest.get("skills", []):
        name = skill.get("name", "<unnamed>")
        url = skill.get("url", "")
        digest = skill.get("digest", "")
        idx = url.find(marker)
        if idx == -1:
            failures.append(f"agent-skills/index.json: {name}: cannot resolve a local path from url {url!r}")
            continue
        rel_path = marker.lstrip("/") + url[idx + len(marker):]
        path = REPO_ROOT / rel_path
        if not path.is_file():
            failures.append(f"agent-skills/index.json: {name}: referenced file missing: {rel_path}")
            continue
        actual = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != digest:
            failures.append(
                f"agent-skills/index.json: {name}: digest mismatch "
                f"(index.json has {digest}, {rel_path} hashes to {actual})"
            )
    return failures


# Handle values arriving from the feed are the only field that used to reach a
# URL or an attribute unvalidated: on / , /search/ and /researchers/ the same
# string escaped `user` for the href, the alt and the link text, but built
# `picSrc` and the inline `onerror=` fallback from the raw value. escapeHtml()
# alone cannot close the onerror case - the HTML parser decodes entities before
# the JS runs, so an escaped quote becomes a real quote again. The fix is to
# validate the handle first, which search/index.html's userCell() already did.
RAW_USER_PATTERNS = (
    "'pics/' + user",
    "'../pics/' + user",
)


def check_no_raw_user_interpolation(pages: list[str]) -> list[str]:
    """Regression guard for the 2026-08-20 fix: a feed-derived handle must be
    validated (the safeUser / HANDLE_RE pattern) before it is used to build a
    URL or an HTML attribute."""
    failures: list[str] = []
    for p in pages:
        body = read(p)
        for pat in RAW_USER_PATTERNS:
            if pat in body:
                failures.append(f"{p}: builds a URL from an unvalidated feed handle ({pat})")
    return failures


# Regression guard for the 2026-08-21 fix, rewritten 2026-10-23 for the
# self-hosted fonts. The Google Fonts <link>s used to ask for `family=Rubik` /
# `family=Alegreya+Sans+SC` with no :wght@ axis, which Google serves as weight
# 400 ONLY - every 500/600/700/800 in the CSS is therefore browser-synthesised,
# not a real face. Both families now live in fonts/ and are declared by the
# @font-face rules at the top of css/tweetfeed.css; this check reads the weights
# declared THERE, so a future rule can't drift to a weight nobody ships.
TRACKED_FONT_FAMILIES = ("Rubik", "Alegreya Sans SC")
FONT_CSS_FILE = "css/tweetfeed.css"
CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
CSS_LEAF_BLOCK_RE = re.compile(r"\{([^{}]*)\}")
FONT_FAMILY_DECL_RE = re.compile(r"font-family\s*:\s*([^;]+);")
FONT_WEIGHT_DECL_RE = re.compile(r"font-weight\s*:\s*(\d+)\s*;")
STYLE_BLOCK_RE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.S | re.I)
SHARED_FONT_CSS_FILES = ("css/tweetfeed.css", "css/index.css", "css/table.css")
FONT_FACE_RE = re.compile(r"@font-face\s*\{([^{}]*)\}")
FONT_FACE_FAMILY_RE = re.compile(r"font-family\s*:\s*['\"]?([^;'\"]+?)['\"]?\s*;")
FONT_FACE_WEIGHT_RE = re.compile(r"font-weight\s*:\s*(\d+)(?:\s+(\d+))?\s*;")
FONT_FACE_URL_RE = re.compile(r"url\(\s*['\"]?([^)'\"]+?)['\"]?\s*\)")


def _font_face_blocks() -> list[str]:
    return FONT_FACE_RE.findall(CSS_COMMENT_RE.sub("", read(FONT_CSS_FILE)))


def _declared_font_weights() -> dict[str, list[tuple[int, int]]]:
    """Per family, the closed (lo, hi) weight intervals the @font-face rules in
    css/tweetfeed.css declare: `font-weight: 400` -> (400, 400), a variable
    `400 700` -> (400, 700)."""
    declared: dict[str, list[tuple[int, int]]] = {}
    for block in _font_face_blocks():
        fam_m = FONT_FACE_FAMILY_RE.search(block)
        weight_m = FONT_FACE_WEIGHT_RE.search(block)
        if not fam_m:
            continue
        # No font-weight descriptor means 400 for @font-face.
        lo = int(weight_m.group(1)) if weight_m else 400
        hi = int(weight_m.group(2) or lo) if weight_m else 400
        declared.setdefault(fam_m.group(1).strip(), []).append((lo, hi))
    return declared


def _weight_loaded(spans: list[tuple[int, int]], weight: int) -> bool:
    return any(lo <= weight <= hi for lo, hi in spans)


def _describe_loaded(spans: list[tuple[int, int]]) -> str:
    return "{" + ", ".join(str(lo) if lo == hi else f"{lo}..{hi}" for lo, hi in sorted(set(spans))) + "}"


def _same_block_family_weights(css_text: str) -> set[tuple[str, int]]:
    """(family, weight) pairs where a tracked font-family and a numeric
    font-weight are set in the SAME leaf declaration block. Comments are
    stripped first so prose that merely mentions a family/weight is never
    mistaken for a rule. No cascade/inheritance resolution on purpose -
    conservative by design, so it can miss cases but must never false-fail."""
    text = CSS_COMMENT_RE.sub("", css_text)
    pairs: set[tuple[str, int]] = set()
    for block in CSS_LEAF_BLOCK_RE.findall(text):
        fam_m = FONT_FAMILY_DECL_RE.search(block)
        weight_m = FONT_WEIGHT_DECL_RE.search(block)
        if not fam_m or not weight_m:
            continue
        fam_value = fam_m.group(1)
        weight = int(weight_m.group(1))
        for family in TRACKED_FONT_FAMILIES:
            if family in fam_value:
                pairs.add((family, weight))
    return pairs


# Families deliberately requested at 400 only, so their bold is synthesised.
# See check_font_weights_loaded's docstring for why these are here.
SYNTHETIC_BOLD_BY_DESIGN = {"Alegreya Sans SC", "Rubik"}


def check_font_weights_loaded(pages: list[str]) -> list[str]:
    """Every font-weight paired with a tracked family in the shared CSS or a
    page's own <style> blocks must be a weight the @font-face rules in
    css/tweetfeed.css declare - otherwise the browser is back to synthesising a
    bold that was never shipped (see TRACKED_FONT_FAMILIES comment above).

    SYNTHETIC_BOLD_BY_DESIGN holds the deliberate exceptions. BOTH of the
    site's families are in it, and both for the same reason: the owner looked
    at the real cuts and rejected them.

    Alegreya Sans SC is the hero wordmark. Its real 700 and 800 are a heavier,
    more condensed face than the 400 the browser was faking, loading them
    visibly changed the wordmark, and it was rejected on sight (2026-08-22).
    .toph1 / .cardTitle are synthesised as a result.

    Rubik went the same way one day later. It dresses the navbar - .tf-wordmark
    at 600, .tf-navlink and .nav-cta at 500 - and switching from a faked bold
    over the 400 to the real 500/600 changed the wordmark's drawing (measured:
    "TweetFeed" at 20px went 101.8px at every weight to 101.8 / 105.85 / 107.8
    / 109.88). The owner rejected that too, so the family went back to
    `family=Rubik` with no weight axis on 2026-08-22 and every Rubik bold on
    the site - navbar, body copy, footer, tables - is synthetic again.

    Both are typographic compromises taken with eyes open, not the bug this
    check exists to catch. Any family added later is still enforced. The
    self-hosted files (2026-10-23) are exactly the static 400 instances those
    plain `family=X` requests returned, so nothing changed visually. Do NOT
    "fix" either of these by declaring a weight range (`font-weight: 400 700`)
    or shipping a variable file without showing the owner a before/after render
    first: that is exactly how both got reverted."""
    shared_pairs = _same_block_family_weights(
        "\n".join(read(name) for name in SHARED_FONT_CSS_FILES)
    )
    failures: list[str] = []
    loaded = _declared_font_weights()
    for p in pages:
        html = read(p)
        if FONT_CSS_FILE not in html:
            continue  # page does not load the stylesheet that declares the fonts
        page_pairs = _same_block_family_weights(
            "\n".join(m.group(1) for m in STYLE_BLOCK_RE.finditer(html))
        )
        for family, weight in sorted(shared_pairs | page_pairs):
            if family in SYNTHETIC_BOLD_BY_DESIGN:
                continue  # deliberate, see the docstring
            if family not in loaded:
                failures.append(f"{p}: {family} is used but has no @font-face in {FONT_CSS_FILE}")
                continue
            if not _weight_loaded(loaded[family], weight):
                failures.append(
                    f"{p}: {family} weight {weight} used but only "
                    f"{_describe_loaded(loaded[family])} declared"
                )
    return failures


# Self-hosted fonts (2026-10-23): the files preloaded on every page. The names
# are the latin subsets of each family; scripts/selfhost_fonts.py writes the tags.
SELF_HOSTED_FONT_PRELOADS = ("fonts/alegreya-sans-sc-latin.woff2", "fonts/rubik-latin.woff2")
GOOGLE_FONT_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")
FONT_PRELOAD_TAG_RE = re.compile(r'<link rel="preload" href="([^"]+)" as="font"[^>]*>')
CSS_LINK_PREFIX_RE = re.compile(r'href="([^"]*?)css/tweetfeed\.min\.css\?v=\d+"')


def check_fonts_self_hosted() -> list[str]:
    """Fonts are served from this repo, not Google. Without the preload the
    text is laid out in the fallback font and re-flows when the file arrives
    (PSI CLS /api/ 0.154, /tos/ 0.216 before the move), so each page must:
    carry no fonts.googleapis.com / fonts.gstatic.com reference, and preload
    each family's latin file with the same path prefix as its own
    css/tweetfeed.min.css link, `as="font"`, type font/woff2, `crossorigin` (a
    preload without it is fetched twice), and no media query. The files, the
    @font-face urls and fonts/OFL.txt must exist on disk. Covers every .html
    plus the Jinja templates so the next regen can't bring Google back."""
    failures: list[str] = []
    face_files: set[str] = set()
    for block in _font_face_blocks():
        for url in FONT_FACE_URL_RE.findall(block):
            rel = norm(url)
            face_files.add(rel)
            if not (REPO_ROOT / rel).is_file():
                failures.append(f"{FONT_CSS_FILE}: @font-face url {url} -> {rel} does not exist")
    for want in SELF_HOSTED_FONT_PRELOADS:
        if want not in face_files:
            failures.append(f"{want} is preloaded by the pages but no @font-face in {FONT_CSS_FILE} uses it")
    if not (REPO_ROOT / "fonts" / "OFL.txt").is_file():
        failures.append("fonts/OFL.txt (licence of the self-hosted fonts) is missing")
    templates = sorted(
        f"scripts/templates/{t.name}" for t in (REPO_ROOT / "scripts" / "templates").glob("*.j2")
    )
    for p in all_html_pages() + templates:
        html = read(p)
        for host in GOOGLE_FONT_HOSTS:
            if host in html:
                failures.append(f"{p}: still references {host}")
        css_m = CSS_LINK_PREFIX_RE.search(html)
        if not css_m:
            continue  # partial or stub without the site stylesheet
        tags = {m.group(1): m.group(0) for m in FONT_PRELOAD_TAG_RE.finditer(html)}
        for want in SELF_HOSTED_FONT_PRELOADS:
            href = css_m.group(1) + want
            tag = tags.get(href)
            if tag is None:
                failures.append(f"{p}: missing font preload {href}")
            elif 'type="font/woff2"' not in tag or "crossorigin" not in tag or "media=" in tag:
                failures.append(f"{p}: font preload {href} must be type=\"font/woff2\", crossorigin, no media")
            if not (REPO_ROOT / want).is_file():
                failures.append(f"{p}: {want} does not exist on disk")
        for href in tags:
            if not (REPO_ROOT / norm(href)).is_file():
                failures.append(f"{p}: font preload {href} does not exist on disk")
    return failures


# Self-hosted Font Awesome (2026-10-24): scripts/selfhost_fontawesome.py writes the
# tags, scripts/subset_fontawesome.py cuts the fonts to the icons the tree names.
FA_CDN_MARK = "ajax/libs/font-awesome/"
FA_DIR = "vendor/fontawesome"
FA_CSS_FILE = f"{FA_DIR}/css/all.min.css"
FA_MANIFEST_FILE = f"{FA_DIR}/icons.txt"
FA_TAG_RE = re.compile(r'(?:<link rel="preload" href|<noscript><link href)="([^"]*vendor/fontawesome/css/all\.min\.css)\?v=(\d+)"([^>]*)>')
FA_RERUN = "rerun scripts/subset_fontawesome.py (needs fonttools + brotli, setup in its docstring)"


def check_fontawesome_self_hosted() -> list[str]:
    """Font Awesome is served from vendor/fontawesome/, not cdnjs (79 + 78 + 14 KB
    of woff2 from a second origin sat in the PSI LCP path). Each page must: carry
    no cdnjs font-awesome reference, and load vendor/fontawesome/css/all.min.css
    twice (preload `as="style"` + onload swap, and <noscript>) with the same path
    prefix as its own css/tweetfeed.min.css link, one ?v=N on every page, and no
    integrity / crossorigin / referrerpolicy (same origin: a crossorigin mismatch
    between preload and stylesheet downloads the file twice). The three fonts are subsets, so an
    icon the tree uses but icons.txt lacks would render as an empty box: every
    fa-NAME token in the text sources (same scan and utility-class list as
    scripts/subset_fontawesome.py) and every content:"\\fXXX" CSS escape must be in
    the manifest. Names FA 5.15.4 does not have (FA6-only) are dead classes the
    subset script already lists, not failures here. Covers every .html plus the
    Jinja templates so the next regen can't bring cdnjs back."""
    failures: list[str] = []
    manifest_path, css_path = REPO_ROOT / FA_MANIFEST_FILE, REPO_ROOT / FA_CSS_FILE
    for rel in (FA_MANIFEST_FILE, FA_CSS_FILE, f"{FA_DIR}/LICENSE.txt"):
        if not (REPO_ROOT / rel).is_file():
            failures.append(f"{rel} is missing")
    if failures:
        return failures
    css = css_path.read_text(encoding="utf-8")
    for url in re.findall(r"url\(([^)]+)\)", css):
        target = css_path.parent / url.strip("\"'").split("#")[0].split("?")[0]
        if not target.is_file():
            failures.append(f"{FA_CSS_FILE}: url({url}) does not exist")

    templates = sorted(
        f"scripts/templates/{t.name}" for t in (REPO_ROOT / "scripts" / "templates").glob("*.j2")
    )
    versions: dict[str, list[str]] = {}  # ?v=N -> pages
    for p in all_html_pages() + templates:
        html = read(p)
        if FA_CDN_MARK in html:
            failures.append(f"{p}: still references cdnjs font-awesome")
        css_m = CSS_LINK_PREFIX_RE.search(html)
        if not css_m:
            continue  # partial or stub without the site stylesheet
        want = css_m.group(1) + f"{FA_DIR}/css/all.min.css"
        tags = FA_TAG_RE.findall(html)
        if len(tags) != 2 or {href for href, _, _ in tags} != {want} or len({v for _, v, _ in tags}) != 1:
            failures.append(f"{p}: needs exactly the FA preload + <noscript> stylesheet for {want}?v=N, found {tags}")
            continue
        versions.setdefault(tags[0][1], []).append(p)
        attrs = [a for _, _, a in tags]
        if any(w in a for a in attrs for w in ("integrity", "crossorigin", "referrerpolicy")):
            failures.append(f"{p}: FA tags must not carry integrity / crossorigin / referrerpolicy (same origin)")
        if sum('as="style"' in a and "onload=" in a for a in attrs) != 1 or sum('rel="stylesheet"' in a for a in attrs) != 1:
            failures.append(f"{p}: FA needs one preload (as=\"style\" + onload swap) and one <noscript> rel=\"stylesheet\"")
    if len(versions) > 1:
        failures.append(
            "FA stylesheet ?v=N is not uniform: "
            + "; ".join(f"?v={v}: {len(ps)} page(s), e.g. {ps[:2]}" for v, ps in sorted(versions.items()))
            + " (set FA_CSS_VERSION in scripts/selfhost_fontawesome.py and rerun it with --apply)"
        )

    manifest = {
        line.strip() for line in manifest_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    name_to_cp = {n: int(cp, 16) for n, cp in fa.ICON_RULE_RE.findall(css)}
    inv = fa.scan(fa.source_files())
    for where in inv.dynamic:
        failures.append(f"{where}: icon name built at run time, cannot be checked; write literal fa-NAME tokens")
    missing = sorted(f"fa-{n}" for n in inv.names if n in name_to_cp and f"fa-{n}" not in manifest)
    if missing:
        failures.append(f"{', '.join(missing)} used in the tree but not in {FA_MANIFEST_FILE}: {FA_RERUN}")
    kept = {name_to_cp[m[3:]] for m in manifest if m[3:] in name_to_cp}
    css_drawn = sorted(f"U+{cp:04X}" for cp in inv.escapes if cp not in kept)
    if css_drawn:
        failures.append(f"CSS content escapes {', '.join(css_drawn)} have no icon in {FA_MANIFEST_FILE}: {FA_RERUN}")
    return failures


# Page-content checks: the 21 hand-written pages carrying real copy.
RSS_LINK_RE = re.compile(
    r'<link rel="alternate" type="application/rss\+xml"[^>]*href="([^"]+)"[^>]*>'
)
RSS_ALLOWED_HREFS = {"https://tweetfeed.live/rss.xml", "rss.xml"}
# Absolute form too: a page in a subfolder cannot use the root-relative path (2026-12-19).
RSS_ALLOWED_FAMILY_RE = re.compile(r"^(?:https://tweetfeed\.live/)?rss/type/[\w-]+\.xml$")


def check_rss_autodiscovery(pages: list[str]) -> list[str]:
    """Every hand-written page should self-declare its RSS feed via a <link
    rel="alternate" type="application/rss+xml"> in <head>, so feed readers
    and crawlers can discover it without a user pasting the URL by hand.
    Added 2026-09-07: feeds/index.html and index.html got one 2026-09-06;
    the other 17 hand-written pages (about, agents, api, blocklists,
    campaigns, changelog, dashboard, docs, graphs, hunt, ioc-types,
    researchers, search, tags, threat-intelligence-guide, tos, trends) did
    not."""
    failures: list[str] = []
    for p in pages:
        matches = RSS_LINK_RE.findall(read(p))
        if len(matches) != 1:
            failures.append(f"{p}: expected exactly 1 RSS autodiscovery <link>, found {len(matches)}")
            continue
        href = matches[0]
        if href in RSS_ALLOWED_HREFS or RSS_ALLOWED_FAMILY_RE.match(href):
            continue
        failures.append(f"{p}: RSS <link> href {href!r} is not rss.xml or a rss/type/<x>.xml path")
    return failures


STATUS_URL = "https://api.tweetfeed.live/v1/status"


def _documented_status_artifact_keys(text: str) -> set[str] | None:
    """Backtick-quoted artifact keys inside StatusDocument.artifacts'
    description block in openapi.yaml, e.g. `today.csv`, `misp`,
    `campaigns.json`. None if the block can't be located (schema reshaped)."""
    m = re.search(
        r"StatusDocument:.*?\n {8}artifacts:\n {10}type: object\n {10}description: \|\n(.*?)\n {10}additionalProperties:",
        text,
        re.S,
    )
    if not m:
        return None
    return set(re.findall(r"`([\w.\-]+)`", m.group(1)))


def check_status_artifacts_documented() -> list[str]:
    """openapi.yaml's StatusDocument.artifacts description hand-lists every
    artifact key as backticked prose; the live /v1/status endpoint is the
    source of truth. Added 2026-09-07 after exclusive.csv shipped without a
    docs update (17 documented vs 18 live keys).

    families (ManifestDocument.families / the /v1/manifest path description)
    are deliberately NOT compared here: their description mixes backtick
    fragments (`lookup/`, `misp/`, `stix/`, `archive/`, `campaigns/`) with
    plain, non-backticked prose ("per-tag/type/user RSS") that does not parse
    into the individual live family names (rss/tag, rss/type, rss/user) - not
    a clean enumerable list, so a regex extraction would spuriously flag
    those as "documented but not live" every run."""
    text = read("openapi.yaml")
    documented = _documented_status_artifact_keys(text)
    if documented is None:
        return ["openapi.yaml: could not locate StatusDocument.artifacts description block (schema reshaped?)"]

    try:
        req = urllib.request.Request(
            f"{STATUS_URL}?cb={random.randint(0, 10 ** 9)}",
            headers={"User-Agent": "tweetfeed-consistency-check"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            live = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        print(f"SKIP (offline): /v1/status unreachable ({e})", file=sys.stderr)
        return []

    live_keys = set(live.get("artifacts", {}).keys())
    failures: list[str] = []
    only_documented = documented - live_keys
    only_live = live_keys - documented
    if only_documented:
        failures.append(
            f"openapi.yaml StatusDocument.artifacts documents keys not in the live /v1/status: {sorted(only_documented)}"
        )
    if only_live:
        failures.append(
            f"openapi.yaml StatusDocument.artifacts is missing live /v1/status keys: {sorted(only_live)}"
        )
    return failures


def check_status_top_level_documented() -> list[str]:
    """openapi.yaml's StatusDocument schema enumerates top-level keys as
    YAML `properties`; the live /v1/status endpoint is the source of truth.
    Added 2026-09-10 alongside the `sources` block, so a future top-level
    addition (or removal) can't silently drift the way
    check_status_artifacts_documented already guards inside `artifacts`."""
    try:
        spec = yaml.safe_load(read("openapi.yaml"))
        documented = set(spec["components"]["schemas"]["StatusDocument"]["properties"].keys())
    except Exception as e:
        return [f"openapi.yaml: could not read StatusDocument.properties ({e})"]

    try:
        req = urllib.request.Request(
            f"{STATUS_URL}?cb={random.randint(0, 10 ** 9)}",
            headers={"User-Agent": "tweetfeed-consistency-check"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            live = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        print(f"SKIP (offline): /v1/status unreachable ({e})", file=sys.stderr)
        return []

    live_keys = set(live.keys())
    failures: list[str] = []
    only_documented = documented - live_keys
    only_live = live_keys - documented
    if only_documented:
        failures.append(
            f"openapi.yaml StatusDocument documents top-level keys not (yet) live in /v1/status: {sorted(only_documented)}"
        )
    if only_live:
        failures.append(
            f"openapi.yaml StatusDocument is missing live /v1/status top-level keys: {sorted(only_live)}"
        )
    return failures


FIRST_STYLE_RE = re.compile(
    r'<link\b[^>]*\brel="stylesheet"|<link\b[^>]*\bas="style"|<style\b', re.I
)
THEME_INIT_REGION_RE = re.compile(r"<!-- site-theme-init -->.*?<!-- /site-theme-init -->", re.S)


def _squash(text: str) -> str:
    """Compare the init region regardless of indentation (tabs in most pages,
    4 spaces in 404.html)."""
    return "\n".join(line.strip() for line in text.strip().splitlines() if line.strip())


def check_theme_init(pages: list[str]) -> list[str]:
    """Every page carries exactly ONE site-theme-init region, identical to
    scripts/templates/_theme_init.html.j2, BEFORE the first stylesheet/<style>
    (otherwise the first paint can flash the wrong theme). The Jinja generator
    templates must carry `{{ shell_theme_init }}` once, in the same place, so
    the 06:00 regen keeps the region on the tag/campaign/tags pages."""
    from render_shell import theme_init_block

    expected = _squash(theme_init_block(""))
    failures: list[str] = []
    for p in pages:
        text = read(p)
        first_style = FIRST_STYLE_RE.search(text)
        limit = first_style.start() if first_style else len(text)
        if p.endswith(".j2"):
            n = text.count("{{ shell_theme_init }}")
            if n != 1:
                failures.append(f"{p}: expected exactly one {{{{ shell_theme_init }}}}, found {n}")
            elif text.index("{{ shell_theme_init }}") > limit:
                failures.append(f"{p}: {{{{ shell_theme_init }}}} comes after the first stylesheet")
            continue
        regions = list(THEME_INIT_REGION_RE.finditer(text))
        if len(regions) != 1 or text.count("<!-- site-theme-init -->") != 1:
            failures.append(f"{p}: expected exactly one site-theme-init region, found {len(regions)}")
            continue
        m = regions[0]
        if _squash(m.group(0)) != expected:
            failures.append(f"{p}: site-theme-init region differs from _theme_init.html.j2")
        if m.start() > limit:
            failures.append(f"{p}: site-theme-init region comes after the first stylesheet")
    return failures


CHECKS = [
    ("Canonical URLs", check_canonicals),
    ("Analytics scripts (anchor + Umami + Ahrefs)", check_analytics),
    ("Meta description length (80-160)", check_meta_description_length),
    ("Single <h1> per page", check_single_h1),
    ("Machine-facing campaigns contract (openapi + discovery docs)", check_machine_surfaces),
    ("Machine-facing /v1/ioc archive contract (openapi + discovery docs)", check_ioc_archive_surfaces),
    ("API surface parity (openapi.yaml paths vs discovery docs)", check_api_surface_parity),
]

# Fixed-file-set enumeration/parity checks (added 2026-09-06): each reads an
# in-repo source of truth and does not depend on MAIN_PAGES, so they take no
# `pages` argument. Kept in their own list rather than folded into CHECKS
# because main() calls every entry in CHECKS with `fn(MAIN_PAGES)`.
ENUMERATION_CHECKS = [
    ("Blocklist enumeration (openapi.yaml BlocklistFile enum vs discovery docs)", check_blocklist_enumeration),
    ("MCP tool parity (server-card.json tools vs discovery docs)", check_mcp_tool_parity),
    ("Data repo README claims (live raw README vs server-card.json, no /v1/year filters)", check_data_readme_claims),
    ("Tag page count (tag_metadata.yaml vs site-wide claims)", check_tag_page_count),
    ("Taxonomy tag count (TAXONOMY_TAG_COUNT vs site-wide claims)", check_taxonomy_tag_count),
    ("Status artifacts documented (openapi.yaml StatusDocument vs live /v1/status)", check_status_artifacts_documented),
    ("Status top-level keys documented (openapi.yaml StatusDocument.properties vs live /v1/status)", check_status_top_level_documented),
]

# Shell checks run over EVERY html page, not just MAIN_PAGES. The shell is on
# all of them, and the 25 tag pages, 10 campaign pages, tags/, ioc-types/ and
# 404.html previously had no nav validation at all.
SHELL_CHECKS = [
    ("Nav matches site_ia (desktop + More + right + mobile)", check_nav_order),
    ("Dropdown menu count (exactly 2)", check_dropdown_menu_count),
    ("Dividers are <hr>, not <div>", check_no_div_divider),
    ("Footer pattern (desktop + mobile)", check_footers),
    ("Footer links match site_ia", check_footer_parity),
    ("Footer column headings present", check_footer_headings),
    ("Nav/footer links resolve", check_links_resolve),
    ("Docs sidebar matches site_ia", check_docs_sidebar),
    ("Theme init region (one, identical, before first stylesheet)", check_theme_init),
    ("Feedback CTA (button, direct template link)", check_feedback_cta),
    ("Font weights used are weights the @font-face rules declare", check_font_weights_loaded),
    ("Duplicate HTML ids", check_duplicate_ids),
    ("ld+json blocks parse as valid JSON", check_jsonld_valid),
    ("FAQPage JSON-LD matches visible faq-section text", check_faq_parity),
]


# Classes whose NAME is built at runtime from the data, so they never appear as
# a literal `class="..."` anywhere and no static audit can see them.
RUNTIME_APPLIED_CLASSES = {
    "css/tweetfeed.css": [".url", ".domain", ".ip", ".sha256", ".md5"],
}


def check_runtime_applied_classes() -> list[str]:
    """The IOC-table row tints are applied by jQuery from the Type column's
    text - index.html:775 and search/index.html:1263 call toggleClass() with it
    on the first draw, and lines 719 / 1215 call addClass(type) on the rows the
    poller appends. Nothing ever writes class="url" into the HTML.

    That makes them invisible to a "which selectors does the markup use" grep.
    On 2026-08-22 exactly that audit called all five dead and removed them, the
    home and /search/ tables went white, and no other check noticed: the served
    HTML was still correct and the breakage only existed once the page painted.

    This check exists so the next person cannot repeat it. If a rule here is
    genuinely obsolete, delete it from this list in the same commit and say why."""
    failures: list[str] = []
    for css_file, selectors in RUNTIME_APPLIED_CLASSES.items():
        text = CSS_COMMENT_RE.sub("", read(css_file))
        for sel in selectors:
            if not re.search(rf"^\s*{re.escape(sel)}\s*(,|\{{)", text, re.M):
                failures.append(
                    f"{css_file}: `{sel}` is missing. It is applied at runtime "
                    f"(see this check's docstring); a grep for class=\"{sel[1:]}\" "
                    f"will never find it, so do not conclude it is unused."
                )
    return failures


# Whole-repo invariants that take no page list.

# ─────────────────────────────────────────────────────────────────────────────
# Hardcoded "past year" counts in meta/og/twitter descriptions
# ─────────────────────────────────────────────────────────────────────────────
# Measured 2026-08-22: three of the four pages that quote a year-window count
# were OVERSTATING it in the SERP snippet. /malicious-ips/ claimed "20k+ past
# year" against a real 9,625; MD5 claimed 3.4k+ against 2,486; URLs claimed
# 58k+ against 53,667. SHA-256 was stale the other way (1.3k+ vs 2,675).
# Nobody noticed because the numbers were typed by hand once and the feed kept
# moving. A threat feed overstating its own corpus in a search result is the
# kind of error that costs more than it gains, so it gets a gate.
#
# Deliberately tolerant in one direction only: understating is allowed (it is
# merely stale), overstating fails. Network failure SKIPS rather than fails,
# so an offline local run of this script stays useful.
#
# The feed URL, the page->type map and the claim regex moved to
# scripts/year_counts.py on 2026-08-23, so bake_year_counts.py generates the
# copy from EXACTLY what this gate reads. They used to be duplicated, which is
# the general shape of the bug that took the daily workflow down that morning:
# a number produced by one code path and judged by another.
def check_year_counts() -> list[str]:
    real = fetch_year_counts()
    if real is None:
        print("  (skipped: year.csv unreachable, offline run)")
        return []
    failures: list[str] = []
    for page, ioc_type in YEAR_CLAIM_PAGES.items():
        html = read(page)
        claims = {m.group(1) for m in YEAR_CLAIM_RE.finditer(html)}
        if not claims:
            failures.append(f"{page}: no 'Nk+ ... past year' claim found; the check has drifted from the copy")
            continue
        actual = real.get(ioc_type, 0)
        for c in claims:
            claimed = int(float(c) * 1000)
            if claimed > actual:
                failures.append(
                    f"{page}: claims {c}k+ {ioc_type} in the past year, real count is {actual:,}"
                )
    return failures


def check_integration_anchors() -> list[str]:
    """Every internal INTEGRATIONS/INTEGRATIONS_MORE href that carries a
    #fragment must resolve: the target file must exist AND contain that
    literal id="...".

    The "Integrated in" band used to be hardcoded HTML on the home page, with
    nothing checking that its links still pointed at a real heading. Once
    OpenCTI/IntelOwl started pointing at our own /hunt/ recipes instead of
    third-party URLs (2026-09-03), a renamed or removed id="stack-..." would
    have rotted the link silently - the band still renders, it just points at
    nothing. This check makes that impossible to ship unnoticed."""
    failures: list[str] = []
    entries = [(i.name, i.href) for i in ia.INTEGRATIONS]
    entries += [(l.label, l.href) for l in ia.INTEGRATIONS_MORE]
    for name, href in entries:
        if href.startswith(("http://", "https://")) or "#" not in href:
            continue
        path, frag = href.split("#", 1)
        target = Path(path) if path.endswith(".html") else Path(path) / "index.html"
        if not (REPO_ROOT / target).is_file():
            failures.append(f"{name} ({href}): target file {target} does not exist")
            continue
        if f'id="{frag}"' not in read(str(target)):
            failures.append(f'{name} ({href}): {target} has no id="{frag}"')
    return failures


def check_dataset_jsonld_freshness_fields() -> list[str]:
    """Every JSON-LD node with "@type": "Dataset" (top-level or nested under
    an "@graph", per _jsonld_nodes) must carry both "dateModified" and
    "temporalCoverage" - the two fields a consumer needs to judge whether a
    dataset listing is stale. Added 2026-09-06: feeds/index.html's Dataset
    block had temporalCoverage but no dateModified, and index.html's
    @graph-nested Dataset had neither."""
    failures: list[str] = []
    for p in all_html_pages():
        for node in _nodes_of_type(_jsonld_nodes(read(p)), "Dataset"):
            missing = [f for f in ("dateModified", "temporalCoverage") if f not in node]
            if missing:
                label = node.get("@id") or node.get("name") or "(unnamed Dataset)"
                failures.append(f"{p}: Dataset {label!r} missing {', '.join(missing)}")
    return failures


HUNT_CARD_RE = re.compile(r'<article class="hnt-card"[^>]*\bdata-stack="([a-z0-9-]+)"', re.I)
HUNT_META_DESC_RE = re.compile(r'<meta name="description" content="(\d+)\s+copy-paste IOC recipes')
HUNT_CHIP_RE = re.compile(
    r'data-stack="([a-z0-9-]+)"[^>]*>[^<]*<span class="hnt-chip-n">(\d+)</span>', re.I
)


def check_hunt_recipe_counts() -> list[str]:
    """hunt/index.html hand-maintains three separate counts of the same
    recipe cards: the meta description's leading "N copy-paste IOC recipes",
    the "All" filter chip, and each per-stack filter chip. None of them is
    derived from the actual <article class="hnt-card"> elements, so adding a
    recipe and forgetting one of the three goes unnoticed - caught 2026-09-06
    at 29 (meta+all chip) vs 30 (actual cards), and the MISP chip at 2 vs 3
    actual misp-tagged cards."""
    text = read("hunt/index.html")
    failures: list[str] = []

    stacks = HUNT_CARD_RE.findall(text)
    total = len(stacks)
    per_stack: dict[str, int] = {}
    for s in stacks:
        per_stack[s] = per_stack.get(s, 0) + 1

    m = HUNT_META_DESC_RE.search(text)
    if not m:
        failures.append('hunt/index.html: meta description does not start with "N copy-paste IOC recipes"')
    elif int(m.group(1)) != total:
        failures.append(
            f"hunt/index.html: meta description claims {m.group(1)} recipes, "
            f'found {total} <article class="hnt-card"> elements'
        )

    chips = HUNT_CHIP_RE.findall(text)
    if not chips:
        failures.append('hunt/index.html: no data-stack chips with a <span class="hnt-chip-n"> count found')
    for stack, n_str in chips:
        n = int(n_str)
        if stack == "all":
            if n != total:
                failures.append(
                    f'hunt/index.html: chip data-stack="all" says {n}, '
                    f'found {total} total <article class="hnt-card"> elements'
                )
        else:
            expected = per_stack.get(stack, 0)
            if n != expected:
                failures.append(
                    f'hunt/index.html: chip data-stack="{stack}" says {n}, '
                    f'found {expected} <article class="hnt-card" data-stack="{stack}"> elements'
                )
    return failures


def check_theme_init_templates() -> list[str]:
    """Same invariant for the generator templates (see check_theme_init)."""
    tpls = sorted(
        f"scripts/templates/{p.name}"
        for p in (REPO_ROOT / "scripts" / "templates").glob("*.j2")
        if not p.name.startswith("_")
    )
    return check_theme_init(tpls)


GLOBAL_CHECKS = [
    ("Fonts self-hosted (no Google hosts, files preloaded and on disk)", check_fonts_self_hosted),
    ("Font Awesome self-hosted (no cdnjs, every fa-NAME in vendor/fontawesome/icons.txt)", check_fontawesome_self_hosted),
    ("Theme init in the generator templates (one {{ shell_theme_init }}, before the first stylesheet)", check_theme_init_templates),
    ("Runtime-applied CSS classes still exist", check_runtime_applied_classes),
    ("No orphan pages (reachable from nav or footer)", check_orphan_pages),
    ("Cache-bust uniform (every versioned local asset)", check_cachebust_uniform),
    ("CSS builds match their sources (scripts/build_css.py)", check_css_builds_fresh),
    ("Templates include the shell partials", check_templates_include_shell),
    ("Year-window counts in descriptions are not overstated", check_year_counts),
    ("Agent Skills index.json digests match SKILL.md files on disk", check_agent_skill_digests),
    ("Integration band anchors resolve (site_ia hrefs -> real id=\"...\")", check_integration_anchors),
    ("Dataset JSON-LD has dateModified + temporalCoverage", check_dataset_jsonld_freshness_fields),
    ("Hunt recipe counts (meta description + chips vs actual cards)", check_hunt_recipe_counts),
]


def check_own_counter(pages: list[str]) -> list[str]:
    """Every page or template that carries the Umami tag also carries the own
    page counter (/_m/v1.js, first party, added 2026-12-13), exactly once.
    404.html must NOT carry it: the address of a 404 is whatever somebody
    typed, and the counter stores paths. The templates are covered because
    the daily regen re-stamps the pages from them."""
    tag = '<script defer src="/_m/v1.js" referrerpolicy="no-referrer"></script>'
    failures: list[str] = []
    for p in pages:
        html = read(p)
        n = html.count(tag)
        if p == "404.html":
            if "/_m/v1.js" in html:
                failures.append(f"{p}: must not carry the own page counter")
            continue
        if "s.tweetfeed.live/script.js" not in html:
            continue
        if n != 1 or html.count("/_m/v1.js") != 1:
            failures.append(f"{p}: own page counter tag expected once, found {n}")
    return failures


def all_html_pages() -> list[str]:
    return sorted(
        str(p.relative_to(REPO_ROOT))
        for p in REPO_ROOT.rglob("*.html")
        if not any(part in (".git", "node_modules") for part in p.parts)
    )


def check_noindex_polarity(pages: list[str]) -> list[str]:
    """Stage pages must ALL carry a noindex meta (stage robots.txt allows
    crawling, so the meta does the blocking); prod pages must NEVER carry one
    (a stage->prod copy that leaks the meta would deindex the live site).
    Repo role is detected via the CNAME file (only prod has one). 404.html is
    exempt in prod: noindex on the 404 page is intentional there too."""
    noindex_re = re.compile(r'<meta name="robots" content="noindex')
    failures: list[str] = []
    for p in pages:
        has = bool(noindex_re.search(read(p)))
        if REPO_IS_PROD:
            if has and p != "404.html":
                failures.append(f"{p}: noindex meta present in PROD (stage-only marker leaked?)")
        elif not has:
            failures.append(f"{p}: missing noindex meta (stage must not be indexable)")
    return failures


def landing_pages() -> list[str]:
    """tag/<slug>/index.html + hub pages + the j2 templates they render from.
    The 2026-06-28 d-md-block fix regressed the next morning because only the
    rendered pages were patched, not the templates, and the daily regen
    re-stamped the bug (caught by audit 2026-07-04)."""
    pages = sorted(
        str(p.relative_to(REPO_ROOT)) for p in (REPO_ROOT / "tag").glob("*/index.html")
    )
    pages += ["tags/index.html", "ioc-types/index.html"]
    pages += sorted(
        str(p.relative_to(REPO_ROOT))
        for p in (REPO_ROOT / "scripts" / "templates").glob("*.j2")
    )
    # Exclude the shell partials: they are fragments included into templates,
    # with no <head> of their own.
    pages = [p for p in pages if not Path(p).name.startswith("_")]
    return [p for p in pages if (REPO_ROOT / p).is_file()]


def main() -> int:
    missing = [p for p in MAIN_PAGES if not (REPO_ROOT / p).is_file()]
    if missing:
        print(f"ERROR: missing main pages in {REPO_ROOT}: {missing}", file=sys.stderr)
        return 2

    total_failures = 0
    for label, fn in CHECKS:
        failures = fn(MAIN_PAGES)
        if not failures:
            print(f"[PASS] {label}: all {len(MAIN_PAGES)} pages OK")
        else:
            print(f"[FAIL] {label}: {len(failures)} issue(s)")
            for f in failures:
                print(f"  - {f}")
            total_failures += len(failures)

    for label, fn in ENUMERATION_CHECKS:
        failures = fn()
        if not failures:
            print(f"[PASS] {label}: OK")
        else:
            print(f"[FAIL] {label}: {len(failures)} issue(s)")
            for f in failures:
                print(f"  - {f}")
            total_failures += len(failures)

    shell_pages = all_html_pages()
    for label, fn in SHELL_CHECKS:
        failures = fn(shell_pages)
        if not failures:
            print(f"[PASS] {label}: all {len(shell_pages)} pages OK")
        else:
            print(f"[FAIL] {label}: {len(failures)} issue(s)")
            for f in failures:
                print(f"  - {f}")
            total_failures += len(failures)

    for label, fn in GLOBAL_CHECKS:
        failures = fn()
        if not failures:
            print(f"[PASS] {label}: OK")
        else:
            print(f"[FAIL] {label}: {len(failures)} issue(s)")
            for f in failures:
                print(f"  - {f}")
            total_failures += len(failures)

    pages_all = all_html_pages()
    role = "prod: must be absent" if REPO_IS_PROD else "stage: must be present"
    failures = check_noindex_polarity(pages_all)
    if not failures:
        print(f"[PASS] Noindex polarity ({role}): all {len(pages_all)} pages OK")
    else:
        print(f"[FAIL] Noindex polarity ({role}): {len(failures)} issue(s)")
        for f in failures:
            print(f"  - {f}")
        total_failures += len(failures)

    pages_css = sorted(set(pages_all) | set(landing_pages()))
    failures = check_stylesheet_present(pages_css)
    if not failures:
        print(f"[PASS] Stylesheet link (site-wide): all {len(pages_css)} pages OK")
    else:
        print(f"[FAIL] Stylesheet link (site-wide): {len(failures)} issue(s)")
        for f in failures:
            print(f"  - {f}")
        total_failures += len(failures)

    rss_pages = sorted(set(MAIN_PAGES) | {"tags/index.html", "ioc-types/index.html"})
    failures = check_rss_autodiscovery(rss_pages)
    if not failures:
        print(f"[PASS] RSS autodiscovery <link> (hand-written pages): all {len(rss_pages)} pages OK")
    else:
        print(f"[FAIL] RSS autodiscovery <link> (hand-written pages): {len(failures)} issue(s)")
        for f in failures:
            print(f"  - {f}")
        total_failures += len(failures)

    # Full-site scan (not just MAIN_PAGES/landing_pages): the chooser link
    # must not reappear anywhere, including stray hub pages no other check
    # covers yet (see MAIN_PAGES comment above on 404.html/tos/malicious-*).
    failures = check_no_chooser_link(pages_all)
    if not failures:
        print(f"[PASS] No issue-chooser links (site-wide): all {len(pages_all)} pages OK")
    else:
        print(f"[FAIL] No issue-chooser links (site-wide): {len(failures)} issue(s)")
        for f in failures:
            print(f"  - {f}")
        total_failures += len(failures)

    # Feed-derived handles must be validated before they reach a URL or an
    # attribute. Site-wide because the same avatar markup is duplicated across
    # index.html, search/ and researchers/.
    failures = check_no_raw_user_interpolation(pages_all)
    if not failures:
        print(f"[PASS] No raw feed handle in a URL/attribute (site-wide): all {len(pages_all)} pages OK")
    else:
        print(f"[FAIL] No raw feed handle in a URL/attribute (site-wide): {len(failures)} issue(s)")
        for f in failures:
            print(f"  - {f}")
        total_failures += len(failures)

    failures = check_no_raw_gh_fetch(pages_all)
    if not failures:
        print(f"[PASS] No JS fetch of raw.githubusercontent.com (site-wide): all {len(pages_all)} pages OK")
    else:
        print(f"[FAIL] No JS fetch of raw.githubusercontent.com (site-wide): {len(failures)} issue(s)")
        for f in failures:
            print(f"  - {f}")
        total_failures += len(failures)

    pages_counter = sorted(set(pages_all) | set(landing_pages()))
    failures = check_own_counter(pages_counter)
    if not failures:
        print(f"[PASS] Own page counter tag (site-wide + templates): all {len(pages_counter)} files OK")
    else:
        print(f"[FAIL] Own page counter tag (site-wide + templates): {len(failures)} issue(s)")
        for f in failures:
            print(f"  - {f}")
        total_failures += len(failures)

    print()
    if total_failures == 0:
        print(f"All checks passed across {len(MAIN_PAGES)} pages.")
        return 0
    print(f"Total: {total_failures} consistency issue(s) across {len(MAIN_PAGES)} pages.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
