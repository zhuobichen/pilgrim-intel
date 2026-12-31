from unittest.mock import AsyncMock, patch
import pytest

import run
from pilgrim import config


@pytest.fixture
def feeds(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_config", None)
    default = tmp_path / "default.yaml"
    custom = tmp_path / "custom.yaml"
    default.write_text("feeds: []", encoding="utf-8")
    custom.write_text("feeds: [{id: local}]", encoding="utf-8")
    monkeypatch.setattr(config, "DEFAULT_CONFIG_PATH", default)
    return str(custom)


def test_switch_config_and_back(feeds):
    assert not config.get_config().get_feed("local")
    assert config.get_config(feeds).get_feed("local")
    assert not config.get_config().get_feed("local")


@pytest.mark.parametrize("custom", [False, True])
def test_all_feeds(feeds, monkeypatch, custom):
    argv = ["run.py", "run", "--config", feeds] if custom else ["run.py"]
    monkeypatch.setattr("sys.argv", argv)
    with patch("pilgrim.engine.run_all_feeds_consolidated") as all_feeds:
        run.main()
        all_feeds.assert_awaited_once_with(feeds if custom else None)


def test_unknown_feed_fails(feeds, monkeypatch):
    monkeypatch.setattr("sys.argv", ["run.py", "run", "-c", feeds, "-f", "absent"])
    with patch("pilgrim.engine.PilgrimStore") as store:
        with pytest.raises(SystemExit, match="Unknown feed: absent"):
            run.main()
        store.assert_not_called()


def test_single_feed_uses_config_and_closes_store_on_failure(feeds, monkeypatch):
    monkeypatch.setattr("sys.argv", ["run.py", "run", "-c", feeds, "-f", "local"])
    with patch("pilgrim.engine.PilgrimStore") as store, patch("pilgrim.engine.FeedRunner") as runner:
        runner.return_value.run = AsyncMock(side_effect=RuntimeError("offline"))
        with pytest.raises(RuntimeError, match="offline"):
            run.main()
        assert runner.call_args.args[0].id == "local"
        store.return_value.close.assert_called_once_with()
