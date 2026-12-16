"""Tests never read .env and never reach the real X API, whatever is configured on this machine."""
import os

os.environ["OW_NO_DOTENV"] = "1"
os.environ["OW_X_MODE"] = "off"
os.environ.pop("OW_X_BEARER_TOKEN", None)
