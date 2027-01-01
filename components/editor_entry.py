"""Configured editor entry path. This is not an authorization boundary."""
import re

DEFAULT_EDITOR_ENTRY = "/editor"
_RESERVED = frozenset({
    "api", "static", "js", "css", "img", "fonts", "assets", "auth", "logos-editor-assets",
    "catalog", "materials", "lecture", "authors", "projects", "works",
    "sources", "info", "dictionary", "openapi", "docs", "redoc",
    "robots", "sitemap", "favicon",
})
_PATH = re.compile(r"/[a-z0-9][a-z0-9-]{2,63}")


def validate_editor_entry(value=None, *, static_url=None):
    path = DEFAULT_EDITOR_ENTRY if value is None else value
    if (not isinstance(path, str) or not _PATH.fullmatch(path)
            or path[1:] in _RESERVED
            or static_url and path == "/" + static_url.lstrip("/").split("/", 1)[0]):
        raise ValueError("Invalid LOGOS_EDITOR_PATH: use a non-reserved single URL segment")
    return path


def entry_candidate(path, *, static_url=None):
    """Only the existing editor HTML route shapes; never a public/API root."""
    if not isinstance(path, str) or not path.startswith('/') or '//' in path:
        return None
    # Accept at most the single historical optional trailing slash.
    clean = path[:-1] if path.endswith('/') else path
    root, _, suffix = clean[1:].partition('/')
    try:
        entry = validate_editor_entry('/'+root, static_url=static_url)
    except ValueError:
        return None
    if suffix in ('', 'categories', 'settings', 'collections') or re.fullmatch(r'drafts/[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', suffix):
        return entry
    return None
