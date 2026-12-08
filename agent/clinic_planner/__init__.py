import os

# Defaults for the team's lab project. Override with environment variables or a .env file.
os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "TRUE")
os.environ.setdefault("GOOGLE_CLOUD_PROJECT", "qwiklabs-gcp-00-bc77d9885078")
# Gemini 3.x is served from the global endpoint. `adk deploy cloud_run` sets GOOGLE_CLOUD_LOCATION
# to the Cloud Run region (us-east1), where the model is not available, so force it here.
os.environ["GOOGLE_CLOUD_LOCATION"] = os.environ.get("GEMINI_LOCATION", "global")

from . import agent  # noqa: E402,F401
