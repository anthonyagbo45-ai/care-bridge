"""Create private local configuration once; never overwrite existing keys.

An existing .env is preserved, except that a missing MFA_SECRET_KEY is
appended (generated fresh) so MFA enrollment works after upgrading.
"""

import base64
import os
import secrets
from pathlib import Path

root = Path(__file__).resolve().parent.parent
path = root / ".env"


def new_key():
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


if path.exists():
    existing = path.read_text()
    if "MFA_SECRET_KEY=" in existing and "MFA_SECRET_KEY=\n" not in existing:
        print("Existing .env preserved. Run python manage.py migrate next.")
    else:
        # Append only; existing keys and values are never rewritten. A
        # later MFA_SECRET_KEY line wins in dotenv loading.
        with path.open("a") as stream:
            stream.write(f"MFA_SECRET_KEY={new_key()}\n")
        print("Existing .env preserved; added a new MFA_SECRET_KEY for MFA enrollment.")
else:
    content = (
        "DJANGO_DEBUG=1\n"
        f"DJANGO_SECRET_KEY={secrets.token_urlsafe(64)}\n"
        f"REPORT_ROOT_KEY={new_key()}\n"
        f"MFA_SECRET_KEY={new_key()}\n"
        "MFA_REQUIRED=0\n"
        "DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1\n"
        "DATABASE_ENGINE=sqlite\n"
        "SITE_URL=http://127.0.0.1:8000\n"
    )
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(content)
    print("Created private .env. Use fictional records for this local pilot.")
