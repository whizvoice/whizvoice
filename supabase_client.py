from supabase import create_client
import logging
import os

try:
    from constants import SUPABASE_URL, SUPABASE_SERVICE_ROLE
except ImportError:
    # For testing environments where constants.py might not exist
    SUPABASE_URL = os.getenv("SUPABASE_URL", "")
    SUPABASE_SERVICE_ROLE = os.getenv("SUPABASE_SERVICE_ROLE", os.getenv("SUPABASE_KEY", ""))

supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE)

try:
    import db_timing
    db_timing.install(supabase)
except Exception as e:  # timing is a diagnostic; it must never stop the server starting
    logging.getLogger(__name__).warning(f"Database call timing not installed: {e}")