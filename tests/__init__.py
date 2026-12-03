import os

# Most tests exercise the app itself; tests/test_security.py turns sign-in on.
os.environ.setdefault("CHARTFLOW_AUTH", "off")
