import os

# Tests exercise the default policy, whatever the local .env points the harness at.
os.environ["HARNESS_SKIP_DOTENV"] = "1"
os.environ.pop("HARNESS_ALLOWED_MODELS", None)
os.environ["HARNESS_PROTECTED_GLOBS"] = "*/private-area/*"
