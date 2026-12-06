import json

from scrub_run_evidence import scrub_evidence


def test_scrubs_secret_environment_values_and_nested_auth_fields(tmp_path):
    artifact = tmp_path / "coordinator.out"
    artifact.write_text("token=token-value key=api-key-value nested=nested-token-value public=kept")
    env = {
        "GITHUB_TOKEN": "token-value",
        "OPENCODE_CONFIG_CONTENT": json.dumps({"provider": {"options": {"apiKey": "api-key-value"}}}),
        "OPENCODE_AUTH_CONTENT": json.dumps({"provider": {"accessToken": "nested-token-value"}}),
    }

    scrub_evidence([artifact], env)

    contents = artifact.read_text()
    assert "token-value" not in contents
    assert "api-key-value" not in contents
    assert "nested-token-value" not in contents
    assert "public=kept" in contents
