"""Configuration behavior for the ManyChat API key."""
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

_SCRIPT = (
    "from flask import Flask\n"
    "from campaign_manager.config import Config\n"
    "app = Flask(__name__)\n"
    "app.config.from_object(Config)\n"
    "print(repr(Config.MANYCHAT_API_KEY))\n"
    "print(repr(app.config['MANYCHAT_API_KEY']))\n"
)


def _load_flask_value(*, manychat_key=None):
    env = os.environ.copy()
    env.pop("MANYCHAT_API_KEY", None)
    env.pop("RAILWAY_ENVIRONMENT", None)
    env["SECRET_KEY"] = "synthetic-test-secret"
    if manychat_key is not None:
        env["MANYCHAT_API_KEY"] = manychat_key

    return subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_unset_manychat_key_defaults_to_empty_string():
    result = _load_flask_value()

    assert result.returncode == 0, result.stderr
    assert result.stdout == "''\n''\n"


def test_configured_manychat_key_is_preserved_verbatim():
    key = " synthetic-manychat-key "
    result = _load_flask_value(manychat_key=key)

    assert result.returncode == 0, result.stderr
    assert result.stdout == (repr(key) + "\n") * 2


def test_configured_manychat_key_reaches_flask_config():
    key = "synthetic-test-manychat-key"
    result = _load_flask_value(manychat_key=key)

    assert result.returncode == 0, result.stderr
    assert result.stdout == (repr(key) + "\n") * 2
