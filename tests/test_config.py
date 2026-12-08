import pytest

from docbot.config import Config, ConfigError


@pytest.mark.parametrize("name", ["module-depth", "max-file-kb", "concurrency"])
def test_non_integer_input_is_a_config_error(name):
    env = {f"INPUT_{name.upper().replace('-', '_')}": "two"}
    with pytest.raises(ConfigError, match=f"{name} must be a whole number, got 'two'"):
        Config.from_env(env)


def test_blank_integer_inputs_use_defaults():
    cfg = Config.from_env({"INPUT_MODULE_DEPTH": "", "INPUT_MAX_FILE_KB": " "})
    assert (cfg.module_depth, cfg.max_file_kb) == (1, 200)


@pytest.mark.parametrize("name", ["module_depth", "max_file_kb"])
def test_integers_below_one_are_rejected(name):
    cfg = Config(repo_name="r", anthropic_api_key="k", dry_run=True, **{name: 0})
    with pytest.raises(ConfigError, match="must be 1 or more"):
        cfg.validate()


def test_concurrency_defaults_to_one_and_reads_input():
    assert Config.from_env({}).concurrency == 1
    assert Config.from_env({"INPUT_CONCURRENCY": "4"}).concurrency == 4


@pytest.mark.parametrize("value", [0, -1, 17])
def test_concurrency_outside_range_is_rejected(value):
    cfg = Config(repo_name="r", anthropic_api_key="k", dry_run=True, concurrency=value)
    with pytest.raises(ConfigError, match="concurrency must be between 1 and 16"):
        cfg.validate()


def test_concurrency_flag_overrides_input(monkeypatch):
    from docbot import __main__ as cli

    monkeypatch.setenv("INPUT_CONCURRENCY", "2")
    cfg = cli.build_config(cli.parse_args(["--concurrency", "5"]))
    assert cfg.concurrency == 5
