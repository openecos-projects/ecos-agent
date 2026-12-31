"""Credentials must be masked before wire sizing, including nested and embedded forms."""

import json

import pytest

from ecos_agent.security.redaction import redact


@pytest.mark.parametrize(
    "key",
    [
        "apiKey",
        "accessToken",
        "refreshToken",
        "clientSecret",
        "privateKey",
        "sessionToken",
        "authToken",
        "secretKey",
        "accessKey",
        "apiToken",
        "userPassword",
        "ECC_API_TOKEN",
        "x-api-key",
        "cloudClientSecret",
        "Authorization",
    ],
)
def test_nested_key_and_inline_assignment(key, monkeypatch):
    monkeypatch.setenv(key, "environment-credential")
    clean = redact(
        {
            "rows": [{key: {"value": "hidden-value"}}],
            "message": f'{key}=hidden-value "{key}": "hidden value with spaces" environment-credential',
            "tokenCount": 27,
        }
    )
    assert clean["rows"] == [{key: "[redacted]"}]
    assert clean["tokenCount"] == 27
    assert "hidden" not in json.dumps(clean)
    assert "environment-credential" not in json.dumps(clean)
    assert redact(clean) == clean


@pytest.mark.parametrize(
    "credential",
    [
        "Bearer never-visible",
        "bearer never-visible",
        "sk-never-visible",
        "sk-proj-never-visible",
        "ghp_never_visible",
        "gho_never_visible",
        "github_pat_never_visible",
        "glpat-never-visible",
        "xoxb-never-visible",
        "AKIA1234567890123456",
        "eyJnever.visible.signature",
    ],
)
def test_standalone_patterns(credential):
    result = redact([f"failed ({credential})", {"message": credential}])
    assert credential not in json.dumps(result)
    assert "[redacted]" in result[0]
    assert redact(result) == result


@pytest.mark.parametrize(
    "header", ["Authorization: ", "Authorization=", "HTTP_AUTHORIZATION=", "Proxy-Authorization: "]
)
@pytest.mark.parametrize(
    "credential",
    [
        "Basic dXNlcjpwYXNz",
        "bEaReR never-visible",
        "TOKEN never-visible",
        'Digest username="private user", nonce="never-visible", response="private"',
    ],
)
def test_authorization_header_masks_entire_credential(header, credential):
    result = redact(header + credential)
    assert result == header + "[redacted]"
    assert redact(result) == result
