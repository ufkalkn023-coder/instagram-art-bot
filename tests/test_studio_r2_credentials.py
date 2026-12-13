from scripts.studio import load_r2_queue_credentials


def _reader(values):
    return lambda variable, profile=None: values.get(variable)


def test_r2_service_loads_only_cloudflare_values_from_the_keychain():
    keychain = {
        "INSTAGRAM_ACCESS_TOKEN": "ig-token",
        "CLOUDFLARE_R2_ACCOUNT_ID": "acct",
        "CLOUDFLARE_R2_ACCESS_KEY_ID": "media-key",
        "CLOUDFLARE_R2_SECRET_ACCESS_KEY": "media-secret",
        "CLOUDFLARE_R2_BUCKET_NAME": "media",
        "CLOUDFLARE_STATE_R2_BUCKET_NAME": "state",
        "CLOUDFLARE_STATE_R2_ACCESS_KEY_ID": "state-key",
        "CLOUDFLARE_STATE_R2_SECRET_ACCESS_KEY": "state-secret",
    }
    environ = {"CLOUDFLARE_R2_BUCKET_NAME": "from-env"}
    missing = load_r2_queue_credentials(environ, reader=_reader(keychain))
    assert missing == []
    assert environ["CLOUDFLARE_R2_BUCKET_NAME"] == "from-env"  # existing values win
    assert environ["CLOUDFLARE_STATE_R2_BUCKET_NAME"] == "state"
    assert "INSTAGRAM_ACCESS_TOKEN" not in environ


def test_missing_cloudflare_values_are_reported():
    missing = load_r2_queue_credentials({}, reader=_reader({}))
    assert "CLOUDFLARE_STATE_R2_BUCKET_NAME" in missing
    assert all(name.startswith("CLOUDFLARE_") for name in missing)
