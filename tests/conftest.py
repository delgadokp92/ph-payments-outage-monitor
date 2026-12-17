"""Tests never read .env and never reach the real X API, whatever is configured on this machine."""
import os

os.environ["OW_NO_DOTENV"] = "1"
os.environ["OW_X_MODE"] = "off"
os.environ.pop("OW_X_BEARER_TOKEN", None)
os.environ["OW_AI_MODE"] = "off"  # and never reach the real Claude API either
os.environ.pop("ANTHROPIC_API_KEY", None)
for _k in ("OW_DATABASE_URL", "DATABASE_URL", "DATABASE_URL_UNPOOLED"):
    os.environ.pop(_k, None)  # tests use their own throwaway SQLite files, never a real database
