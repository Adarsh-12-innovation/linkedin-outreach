def test_settings_defaults(monkeypatch):
    monkeypatch.delenv("V2_COOLDOWN_DAYS", raising=False)
    import importlib, v2.config as c
    importlib.reload(c)
    assert c.SETTINGS.cooldown_days == 7
    assert c.SETTINGS.fit_threshold == 75
    assert c.SETTINGS.enable_xray is False
    assert not hasattr(c.SETTINGS, "enable_reddit") and not hasattr(c.SETTINGS, "enable_telegram")

def test_settings_env_override(monkeypatch):
    monkeypatch.setenv("V2_COOLDOWN_DAYS", "3")
    import importlib, v2.config as c
    importlib.reload(c)
    assert c.SETTINGS.cooldown_days == 3
