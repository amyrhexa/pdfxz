from pdfxz import config


def test_theme_roundtrip_and_bad_file(tmp_path, monkeypatch):
    monkeypatch.setenv("PDFXZ_CONFIG_DIR", str(tmp_path))
    assert config.load_theme() is None
    assert config.load_theme("x") == "x"
    config.save_theme("nord")
    assert config.load_theme() == "nord"
    config.config_path().write_text("{broken")
    assert config.load_config() == {}


def test_config_dir_xdg(tmp_path, monkeypatch):
    monkeypatch.delenv("PDFXZ_CONFIG_DIR", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    if config.os.name != "nt":
        assert config.config_dir() == tmp_path / "pdfxz"
