import os

# Tests must never pick up a developer's real .env keys.
os.environ["DICTATION_EVAL_NO_DOTENV"] = "1"
