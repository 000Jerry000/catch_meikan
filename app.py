"""Entry point for Vercel. On your own computer, use `python manage.py serve`."""

import os

from webapp import create_app

missing = [name for name in ("DATABASE_URL", "SECRET_KEY") if not os.environ.get(name)]
if missing:
    raise RuntimeError(f"Add {' and '.join(missing)} under Settings > Environment Variables in Vercel, then redeploy.")

app = create_app(https=True)
