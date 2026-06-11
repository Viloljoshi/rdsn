"""Config: file round-trip + env-override precedence."""

from radiantshield_cli.config import load_config


def test_defaults(rs_home):
    cfg = load_config()
    assert cfg.gateway_url == "http://localhost:8000"
    assert cfg.scp_port == 11112
    assert cfg.scp_ae == "DICOM_SCP"
    assert cfg.pacs_host is None


def test_save_and_reload(rs_home):
    cfg = load_config()
    cfg.gateway_url = "https://gw.example.com"
    cfg.pacs_host = "10.0.0.5"
    cfg.pacs_port = 104
    cfg.pacs_ae = "HOSP_PACS"
    path = cfg.save()
    assert path.is_file()

    reloaded = load_config()
    assert reloaded.gateway_url == "https://gw.example.com"
    assert reloaded.pacs_host == "10.0.0.5"
    assert reloaded.pacs_port == 104
    assert reloaded.pacs_ae == "HOSP_PACS"


def test_env_overrides_file(rs_home, monkeypatch):
    cfg = load_config()
    cfg.gateway_url = "https://from-file"
    cfg.scp_port = 11112
    cfg.save()

    monkeypatch.setenv("RS_GATEWAY_URL", "https://from-env")
    monkeypatch.setenv("RS_SCP_PORT", "12345")
    reloaded = load_config()
    assert reloaded.gateway_url == "https://from-env"
    assert reloaded.scp_port == 12345


def test_invalid_int_env_ignored(rs_home, monkeypatch):
    monkeypatch.setenv("RS_SCP_PORT", "not-a-number")
    cfg = load_config()
    assert cfg.scp_port == 11112  # falls back to default


def test_paths_under_home(rs_home):
    cfg = load_config()
    assert cfg.config_path.name == "config.toml"
    assert cfg.token_path.name == "token"
    assert cfg.jobs_dir.name == "jobs"
    assert str(cfg.jobs_dir).startswith(str(cfg.home))
