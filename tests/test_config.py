import pytest

from docbot.config import Config, ConfigError


@pytest.mark.parametrize("name", ["module-depth", "max-file-kb"])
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
