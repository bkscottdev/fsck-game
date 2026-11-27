"""Config tests. Pure logic, run locally."""

import pytest

from fsck import config


def test_difficulty_table_has_one_row_per_round():
    assert [config.difficulty(n).round for n in range(1, config.ROUNDS + 1)] == list(range(1, 11))


def test_difficulty_only_gets_harder():
    rows = config.DIFFICULTY
    for easier, harder in zip(rows, rows[1:]):
        assert harder.time_limit_s <= easier.time_limit_s
        assert harder.threats >= easier.threats
        assert harder.decoys >= easier.decoys
        assert set(easier.techniques) <= set(harder.techniques)
        assert harder.hint_level <= easier.hint_level


def test_env_file_is_read_and_real_env_wins(tmp_path, monkeypatch):
    env_file = tmp_path / "env"
    env_file.write_text("SPRITE_TOKEN='from-file'\nFSCK_WORLD_SPRITE=fsck-world-file\n# comment\n")
    monkeypatch.setattr(config, "ENV_FILE", env_file)
    monkeypatch.delenv("SPRITE_TOKEN", raising=False)
    monkeypatch.setenv("FSCK_WORLD_SPRITE", "fsck-world-env")
    s = config.load_settings()
    assert s.sprite_token == "from-file"
    assert s.world_sprite == "fsck-world-env"


def test_missing_token_says_how_to_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / "absent")
    monkeypatch.delenv("SPRITE_TOKEN", raising=False)
    with pytest.raises(config.ConfigError, match="run scripts/up.sh"):
        config.load_settings()
