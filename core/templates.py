"""
core/templates.py
-----------------
Centralized Jinja2 template engine configuration with global helper functions:
- get_dashboard_url: role-aware dashboard resolution
- get_role_display_name: clean UI role formatting
"""
from fastapi.templating import Jinja2Templates
from core.rbac import get_dashboard_url, get_role_display_name
from time_utils import to_utc

templates = Jinja2Templates(directory="templates")
templates.env.globals["get_dashboard_url"] = get_dashboard_url
templates.env.globals["get_role_display_name"] = get_role_display_name
# Timestamps arrive naive from SQLite and aware from PostgreSQL; compare them
# through one helper so a template never mixes the two.
templates.env.globals["to_utc"] = to_utc
