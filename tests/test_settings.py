"""Tests for required application settings without external services."""

import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
IMPORT_SETTINGS = "from ai_platform.config import settings"


def _run_settings_import(
    litellm_key: str | None,
    api_auth_key: str | None = "test-api-auth-key",
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    python_path = str(ROOT / "src")
    if environment.get("PYTHONPATH"):
        python_path += os.pathsep + environment["PYTHONPATH"]
    environment["PYTHONPATH"] = python_path
    environment["PYTHON_DOTENV_DISABLED"] = "true"

    if litellm_key is None:
        environment.pop("LITELLM_API_KEY", None)
    else:
        environment["LITELLM_API_KEY"] = litellm_key

    if api_auth_key is None:
        environment.pop("API_AUTH_KEY", None)
    else:
        environment["API_AUTH_KEY"] = api_auth_key

    return subprocess.run(
        [sys.executable, "-c", IMPORT_SETTINGS],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def test_missing_litellm_key_fails_without_exposing_a_value():
    result = _run_settings_import(None)

    assert result.returncode != 0
    assert "Required environment variable LITELLM_API_KEY is not set." in result.stderr
    assert result.stdout == ""


def test_supplied_litellm_key_is_accepted_without_outputting_it():
    test_key = "test-only-secret-value"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import os; from ai_platform.config import settings; "
                "accepted = settings.litellm.api_key == os.environ['LITELLM_API_KEY']; "
                "print('configured' if accepted else 'invalid')"
            ),
        ],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "PYTHON_DOTENV_DISABLED": "true",
            "LITELLM_API_KEY": test_key,
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stdout.strip() == "configured"
    assert test_key not in result.stdout
    assert test_key not in result.stderr


def test_missing_api_auth_key_fails_clearly_without_exposing_a_value():
    result = _run_settings_import("test-litellm-key", api_auth_key=None)

    assert result.returncode != 0
    assert "Required environment variable API_AUTH_KEY is not set." in result.stderr
    assert result.stdout == ""


def test_supplied_api_auth_key_is_accepted_without_outputting_it():
    test_key = "test-only-api-auth-secret"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from ai_platform.config import settings; "
                "safe = bool(settings.api_auth_key) and "
                "settings.api_auth_key not in repr(settings); "
                "print('configured' if safe else 'invalid')"
            ),
        ],
        cwd=ROOT,
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "PYTHON_DOTENV_DISABLED": "true",
            "LITELLM_API_KEY": "test-litellm-key",
            "API_AUTH_KEY": test_key,
        },
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stdout.strip() == "configured"
    assert test_key not in result.stdout
    assert test_key not in result.stderr


def test_dotenv_file_is_parsed_as_data_not_executed(tmp_path):
    config_package = tmp_path / "src" / "ai_platform" / "config"
    config_package.mkdir(parents=True)
    for filename in ("__init__.py", "settings.py"):
        shutil.copyfile(
            ROOT / "src" / "ai_platform" / "config" / filename,
            config_package / filename,
        )

    marker = tmp_path / "shell-execution-marker"
    (tmp_path / ".env").write_text(
        f"LITELLM_API_KEY=$(touch {marker})\nAPI_AUTH_KEY=test-api-auth-key\n"
    )
    environment = os.environ.copy()
    environment.pop("LITELLM_API_KEY", None)
    environment.pop("PYTHON_DOTENV_DISABLED", None)
    environment["PYTHONPATH"] = str(tmp_path / "src")

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from ai_platform.config import settings; "
                "print('configured' if settings.litellm.api_key.startswith('$(') "
                "else 'unexpected')"
            ),
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert result.stdout.strip() == "configured"
    assert not marker.exists()


def test_llm_and_embedding_clients_receive_shared_key_and_base_url(monkeypatch):
    from ai_platform import llm
    from ai_platform.config import settings
    from ai_platform.embeddings import client as embeddings

    constructor_calls = []

    class MockOpenAI:
        def __init__(self, **kwargs):
            constructor_calls.append(kwargs)

    monkeypatch.setattr(llm, "OpenAI", MockOpenAI)
    monkeypatch.setattr(embeddings, "OpenAI", MockOpenAI)

    llm.LLMService()
    embeddings.EmbeddingClient()

    expected_key = os.environ["LITELLM_API_KEY"]
    expected_base_url = f"{settings.litellm.base_url}/"
    clients_are_configured = len(constructor_calls) == 2 and all(
        call.get("api_key") == expected_key
        and call.get("base_url") == expected_base_url
        for call in constructor_calls
    )
    assert clients_are_configured, (
        "LLM clients must share the configured key and base URL"
    )
