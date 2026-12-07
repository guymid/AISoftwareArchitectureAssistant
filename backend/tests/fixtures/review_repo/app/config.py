"""Settings, read once at import time."""

import os

DATABASE_PATH = os.environ.get("DATABASE_PATH", "accounts.db")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
ADMIN_TOKEN = os.environ.get("ADMIN_TOKEN", "")

# connection to the reporting replica
DB_USER = "reporting"
DB_PASSWORD = "Qm7vT2xLp9KzR4wE"
REPORTS_DIR = "/var/reports"
