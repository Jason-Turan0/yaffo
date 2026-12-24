"""MkDocs hook: keep the developer docs out of the site's search.

They are published for direct links but aren't in the navigation, and readers of the
user guide shouldn't have to search past them.
"""


def on_page_markdown(markdown, page, **_):
    if page.file.src_uri.startswith("development/"):
        page.meta["search"] = {"exclude": True}
