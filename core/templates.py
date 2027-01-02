"""
core/templates.py
-----------------
Centralized Jinja2 template engine configuration with global helper functions:
- get_dashboard_url: role-aware dashboard resolution
- get_role_display_name: clean UI role formatting
"""
import json

from fastapi.templating import Jinja2Templates
from core.rbac import get_dashboard_url, get_role_display_name
from time_utils import to_utc


def script_json(value) -> str:
    """
    JSON for embedding inside a <script> block.

    json.dumps alone leaves "</script>" intact, which lets a group name or exam
    title close the script element and inject markup. Escaping the characters
    that can end a script or a JS literal keeps the data inert while still
    parsing as JSON.
    """
    dumped = json.dumps(value)
    return (
        dumped.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )

def csrf_token_for_request(request) -> str:
    """
    CSRF token for the page that is being rendered.

    The JSON endpoints authenticate with the same session cookie the pages use,
    so a page needs a token it can send back in an X-CSRF-Token header. The token
    is signed and bound to the session (see csrf.py).
    """
    if request is None:
        return ""
    from csrf import generate_csrf_token
    return generate_csrf_token(request)


templates = Jinja2Templates(directory="templates")
# Inline SVG icons: the UI must not depend on the machine having an emoji font.
from core.icons import icon as _icon
templates.env.globals["icon"] = _icon
templates.env.globals["get_dashboard_url"] = get_dashboard_url
templates.env.globals["get_role_display_name"] = get_role_display_name
# Timestamps arrive naive from SQLite and aware from PostgreSQL; compare them
# through one helper so a template never mixes the two.
templates.env.globals["to_utc"] = to_utc
templates.env.globals["csrf_token_for_request"] = csrf_token_for_request

from jinja2 import pass_context


@pass_context
def page_url(context, page, param="page", page_size=None, page_size_param="page_size") -> str:
    """A pager link that keeps the rest of the query string.

    The pagers used to emit "?page=N&page_size=M" and nothing else, so paging a
    filtered list threw the filter away: a teacher who searched a cohort, then
    clicked page 2, was looking at the whole cohort again. Every other query
    parameter the page was opened with is carried through here, and only the
    page (and optionally the page size) is replaced.
    """
    request = context.get("request")
    params = []
    if request is not None:
        for key, value in request.query_params.multi_items():
            if key in (param, page_size_param):
                continue
            params.append((key, value))
    params.append((param, str(page)))
    if page_size is not None:
        params.append((page_size_param, str(page_size)))
    from urllib.parse import urlencode
    query = urlencode(params)
    path = request.url.path if request is not None else ""
    return f"{path}?{query}" if query else path

templates.env.globals["page_url"] = page_url

# CSP nonce: every inline <script> carries it, so the policy can drop
# 'unsafe-inline' for script elements.
from core.csp import csp_nonce
templates.env.globals["csp_nonce"] = csp_nonce
templates.env.filters["script_json"] = script_json
