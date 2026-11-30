from app.localenv import load_env_file, mask_uri


def test_mask_uri_hides_credentials_and_host():
    msg = "bad auth for mongodb+srv://user:p%40ss@cluster0.abc.mongodb.net/homz?retryWrites=true and mongodb://u:p@h:27017"
    out = mask_uri(msg)
    assert "p%40ss" not in out and "cluster0" not in out and "u:p@h" not in out
    assert out.count("mongodb://<masked>") == 2


def test_env_loader_never_sets_placeholder_and_tolerates_missing_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("HOMZ_MONGODB_URI=mongodb://x\nHOMZ_PLACEHOLDER_PATH=foo\nOTHER=1\n")
    monkeypatch.delenv("HOMZ_MONGODB_URI", raising=False)
    monkeypatch.delenv("HOMZ_PLACEHOLDER_PATH", raising=False)
    monkeypatch.delenv("OTHER", raising=False)
    assert load_env_file(f)
    import os

    assert os.environ["HOMZ_MONGODB_URI"] == "mongodb://x"
    assert "HOMZ_PLACEHOLDER_PATH" not in os.environ and "OTHER" not in os.environ
    monkeypatch.delenv("HOMZ_MONGODB_URI")
    assert load_env_file(tmp_path / "missing.env") is False
