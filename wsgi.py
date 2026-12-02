# Vercel entry point. Import the main Flask app first, then register the
# existing Excel backup routes on that same app instance.
from app import app
import backup  # noqa: F401 - importing registers backup routes

