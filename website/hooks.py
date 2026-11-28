"""MkDocs hooks for the Couchdogs website (ADR 0044).

The site is built from files that live where people working in the repo read
them: the README is the home page, CONTRIBUTING.md and client/README.md are
pages, the logo comes from brand/. Nothing is copied into docs/, so each thing
is still said in one place. Links are written for GitHub (relative to the file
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
    "index.md": "README.md",
    "contributing.md": "CONTRIBUTING.md",
    "client.md": "client/README.md",
    "assets/couchdogs-mark-dark.svg": "brand/couchdogs-mark-dark.svg",
    "assets/couchdogs-logo.svg": "brand/couchdogs-logo.svg",
    "assets/couchdogs-icon.svg": "brand/couchdogs-icon.svg",
    "assets/site.css": "website/site.css",
}
TO_SITE = {repo: site for site, repo in OUTSIDE.items()}
TO_SITE["docs/decisions"] = "decisions/index.md"

LINK = re.compile(r'(\]\(|src=")([^)"#\s]+)(#[^)"\s]*)?')


def _repo_path(src_uri):
    return OUTSIDE.get(src_uri, "docs/" + src_uri)


def _decisions_index():
    rows = []
    for adr in sorted((ROOT / "docs/decisions").glob("[0-9]*.md")):
        title = adr.read_text(encoding="utf-8").splitlines()[0].lstrip("# ")
        rows.append(f"- [{title}]({adr.name})")
    return ("# Decisions\n\nEvery choice between real alternatives is an "
            "architecture decision record (ADR), numbered in order.\n\n"
            + "\n".join(rows) + "\n")


def on_files(files, config):
    for site, repo in OUTSIDE.items():
        if site.endswith(".md"):
            content = (ROOT / repo).read_text(encoding="utf-8")
            if site == "index.md":
                # The README opens with the logo, not a heading, so the theme
                # would add one ("Home"); the logo is the page's title.
                content = ("---\ntitle: Couchdogs\n---\n"
                           "<style>.md-content__inner > h1:first-child"
                           "{display:none}</style>\n\n" + content)
        else:
            content = (ROOT / repo).read_bytes()
        files.append(File.generated(config, site, content=content))
    files.append(File.generated(config, "decisions/index.md",
                                content=_decisions_index()))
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
