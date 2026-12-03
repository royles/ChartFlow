"""The names and rules that differ between the apps sharing this package.

Everything else in `backend/security/` is identical in ChartFlow and DocFlow.
"""

import re

APP = "ChartFlow"
PREFIX = "CHARTFLOW"
TOKEN_PREFIX = "cf"

# Shown on the OAuth consent page, after "wants to use ... as you."
CONSENT_NOTE = "It will see what you can see, and data sources set to do-as will run its queries as you."

# Requests that need the admin role, as (methods, path pattern). Everything else
# under /api needs only a signed-in user with the role for the surface used.
# Data sources are not listed: any user may make one, and only its owner or an
# admin may change it (checked by the service and in the store's SQL).
_WRITE = {"POST", "PUT", "PATCH", "DELETE"}
ADMIN_ROUTES = [
    ({"PUT", "POST"}, re.compile(r"^/api/models(/test)?$")),
    ({"PUT"}, re.compile(r"^/api/advanced$")),
    ({"GET"}, re.compile(r"^/api/audit(/export)?$")),
    ({"GET", *_WRITE}, re.compile(r"^/api/auth/users(/.*)?$")),
]
