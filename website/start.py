"""Starts RAMS as a website, using settings from the environment. docs/WEBSITE.md explains each one."""
import json
import os
import secrets as random_text
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
NEEDED = {
    "RAMS_URL": "the address students open, such as https://rams.example.com",
    "RAMS_SECRET": "a random text of at least 32 characters. Here is a fresh one: " + random_text.token_hex(32),
    "SIGN_IN_CLIENT_ID": "from Google Cloud, under Credentials",
    "SIGN_IN_CLIENT_SECRET": "from Google Cloud, under Credentials",
}


def problems(env) -> list:
    found = [f"{name} is missing: {what}" for name, what in NEEDED.items() if not env.get(name, "").strip()]
    if env.get("RAMS_SECRET") and len(env["RAMS_SECRET"]) < 32:
        found.append("RAMS_SECRET is too short. Use at least 32 characters.")
    url = env.get("RAMS_URL", "")
    if url and not url.startswith(("https://", "http://localhost")):
        found.append("RAMS_URL must start with https://, or sign-in would not be safe.")
    return found


def sign_in_settings(env) -> str:
    import hashlib
    values = {
        "redirect_uri": env["RAMS_URL"].rstrip("/") + "/oauth2callback",
        "cookie_secret": hashlib.sha256(b"cookies\n" + env["RAMS_SECRET"].encode()).hexdigest(),
        "client_id": env["SIGN_IN_CLIENT_ID"],
        "client_secret": env["SIGN_IN_CLIENT_SECRET"],
        "server_metadata_url": env.get("SIGN_IN_METADATA_URL") or "https://accounts.google.com/.well-known/openid-configuration",
    }
    return "[auth]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items())


def main() -> None:
    if sys.version_info < (3, 10):
        sys.exit("The website version of RAMS needs Python 3.10 or newer. RAMS on your own computer works with 3.9.")
    found = problems(os.environ)
    if found:
        sys.exit("RAMS cannot start as a website yet:\n- " + "\n- ".join(found))
    file = Path(tempfile.mkdtemp(prefix="rams-")) / "secrets.toml"  # a folder only this user can open
    file.write_text(sign_in_settings(os.environ), encoding="utf-8")
    os.chdir(HERE)
    env = {**os.environ, "RAMS_MODE": "website"}
    if env.get("GOOGLE_CALENDAR", "").strip().lower() == "on" and not env.get("SIGN_IN_METADATA_URL"):  # the same Google client can do both
        env["GOOGLE_CLIENT_ID"], env["GOOGLE_CLIENT_SECRET"] = env["SIGN_IN_CLIENT_ID"], env["SIGN_IN_CLIENT_SECRET"]
    for name in ("SIGN_IN_CLIENT_SECRET", "GEMINI_API_KEY", "NVIDIA_API_KEY", "CALENDAR_ICS_URL", "PHONE_CHANNEL", "GOOGLE_CALENDAR_ACCESS"):
        env.pop(name, None)  # not needed from here on
    command = [sys.executable, "-m", "streamlit", "run", "app.py", "--server.address=0.0.0.0", f"--server.port={os.getenv('PORT', '8501')}",
               "--server.headless=true", "--client.showErrorDetails=none", f"--secrets.files={file}"]
    os.execvpe(command[0], command, env)


if __name__ == "__main__":
    main()
