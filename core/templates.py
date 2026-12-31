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

templates = Jinja2Templates(directory="templates")
templates.env.globals["get_dashboard_url"] = get_dashboard_url
templates.env.globals["get_role_display_name"] = get_role_display_name
# Timestamps arrive naive from SQLite and aware from PostgreSQL; compare them
# through one helper so a template never mixes the two.
templates.env.globals["to_utc"] = to_utc
templates.env.filters["script_json"] = script_json
