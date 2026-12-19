"""Tests for core/logging_utils.py and extended diagnostics log tails."""

import logging

from core import diagnostics, logging_utils


def test_rotate_if_oversized_rotates_and_keeps_backup(tmp_path):
    log = tmp_path / "stderr.log"
    log.write_text("x" * 100, encoding="utf-8")

    assert logging_utils.rotate_if_oversized(str(log), max_bytes=200, backups=1) is False
    assert log.exists()
    assert not (tmp_path / "stderr.log.1").exists()

    assert logging_utils.rotate_if_oversized(str(log), max_bytes=50, backups=1) is True
    assert not log.exists()
    assert (tmp_path / "stderr.log.1").read_text(encoding="utf-8") == "x" * 100


def test_append_rotating_log_rolls_over_and_appends(tmp_path):
    log = tmp_path / "sub" / "app.log"
    logging_utils.append_rotating_log(str(log), "first-entry\n", max_bytes=16, backups=1)
    assert log.read_text(encoding="utf-8") == "first-entry\n"

    logging_utils.append_rotating_log(str(log), "second-entry-big\n", max_bytes=16, backups=1)
    logging_utils.append_rotating_log(str(log), "third\n", max_bytes=16, backups=1)

    assert (tmp_path / "sub" / "app.log.1").exists()
    assert "third" in log.read_text(encoding="utf-8")


def test_log_throttled_limits_repeated_emissions():
    logging_utils.reset_throttle_cache()
    logger = logging_utils.get_logger("test_throttle")
    records: list[str] = []

    class _Collector(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = _Collector(level=logging.WARNING)
    prev_prop = logger.propagate
    logger.propagate = False
    logger.addHandler(handler)
    try:
        assert logging_utils.log_throttled(
            logger, "k1", "boom %d", 1, interval=60.0, level=logging.WARNING
        ) is True
        assert logging_utils.log_throttled(
            logger, "k1", "boom %d", 2, interval=60.0, level=logging.WARNING
        ) is False
        assert logging_utils.log_throttled(
            logger, "k2", "other %d", 3, interval=60.0, level=logging.WARNING
        ) is True
    finally:
        logger.removeHandler(handler)
        logger.propagate = prev_prop
        logging_utils.reset_throttle_cache()

    assert records == ["boom 1", "other 3"]


def test_diagnostics_includes_faulthandler_and_app_log_tails(tmp_path, monkeypatch):
    import core.config as config_mod

    monkeypatch.setattr(config_mod, "get_user_data_dir", lambda: str(tmp_path))
    (tmp_path / "faulthandler.log").write_text("fatal stack line\n", encoding="utf-8")
    (tmp_path / "app.log").write_text("2026-01-01 [INFO] colorink.sync: ok\n", encoding="utf-8")

    report = diagnostics.collect_diagnostics()
    assert "[原生崩溃栈 faulthandler.log tail]" in report
    assert "fatal stack line" in report
    assert "[运行日志 app.log tail]" in report
    assert "colorink.sync: ok" in report


def test_import_companion_before_config_does_not_deadlock():
    import subprocess
    import sys

    res = subprocess.run(
        [sys.executable, "-c", "import core.csp_companion_sync; import core.config; print('OK')"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "OK"
