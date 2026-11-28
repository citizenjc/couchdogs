"""MkDocs hooks for the Couchdogs website (ADR 0044).

The site is built from files that live where people working in the repo read
them: CONTRIBUTING.md is a page, the logo and font come from brand/. Nothing is
copied into docs/, so each thing is still said in one place. Links are written for GitHub (relative to the file
in the repo); this rewrites them for the site, and sends links to anything
that is not a page (code, compose files, LICENSE) to the file on GitHub.
"""

import posixpath
import re
from pathlib import Path

from mkdocs.structure.files import File

ROOT = Path(__file__).resolve().parent.parent
BLOB = "https://github.com/citizenjc/couchdogs/blob/main/"
TREE = "https://github.com/citizenjc/couchdogs/tree/main/"

# Site page (src_uri) -> file in the repo, for pages that live outside docs/.
OUTSIDE = {
    "contributing.md": "CONTRIBUTING.md",
    "assets/couchdogs-mark-dark.svg": "brand/couchdogs-mark-dark.svg",
    "assets/couchdogs-logo.svg": "brand/couchdogs-logo.svg",
    "assets/couchdogs-icon.svg": "brand/couchdogs-icon.svg",
    "assets/site.css": "website/site.css",
    "assets/Quicksand-Bold.ttf": "brand/fonts/Quicksand-Bold.ttf",
    "assets/couchdogs-social.png": "brand/couchdogs-social.png",
}
TO_SITE = {repo: site for site, repo in OUTSIDE.items()}

LINK = re.compile(r'(\]\(|src=")([^)"#\s]+)(#[^)"\s]*)?')


def _repo_path(src_uri):
    return OUTSIDE.get(src_uri, "docs/" + src_uri)


def on_files(files, config):
    for site, repo in OUTSIDE.items():
        if site.endswith(".md"):
            content = (ROOT / repo).read_text(encoding="utf-8")
        else:
            content = (ROOT / repo).read_bytes()
        files.append(File.generated(config, site, content=content))
    # The home page is the landing page (website/overrides/home.html), which
    # draws everything itself; this page only picks that template.
    files.append(File.generated(config, "index.md",
                                content="---\ntemplate: home.html\ntitle: Couchdogs\n---\n"))
    return files


def on_page_markdown(markdown, page, config, files):
    here = posixpath.dirname(_repo_path(page.file.src_uri))
    page_dir = posixpath.dirname(page.file.src_uri)

    def fix(m):
        lead, target, anchor = m.group(1), m.group(2), m.group(3) or ""
        if re.match(r"^[a-z]+:", target) or target.startswith("/"):
            return m.group(0)
        repo = posixpath.normpath(posixpath.join(here, target))
        site = TO_SITE.get(repo)
        if site is None and repo.startswith("docs/"):
            candidate = repo[len("docs/"):]
            f = files.get_file_from_path(candidate)
            # Excluded working notes (superpowers/) are linked on GitHub.
            if f is not None and not f.inclusion.is_excluded():
                site = candidate
        if site is None:
            base = TREE if (ROOT / repo).is_dir() else BLOB
            return f"{lead}{base}{repo}{anchor}"
        return f"{lead}{posixpath.relpath(site, page_dir or '.')}{anchor}"

    return LINK.sub(fix, markdown)
