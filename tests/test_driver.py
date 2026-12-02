from types import SimpleNamespace

import pytest

from ghosdr.device import _compat, driver


def _error(errno: int) -> OSError:
    error = OSError()
    error.errno = errno
    return error


def _fake_librtlsdr(count: int) -> SimpleNamespace:
    return SimpleNamespace(
        librtlsdr=SimpleNamespace(rtlsdr_get_device_count=lambda: count)
    )


def test_missing_driver_is_windows_only(monkeypatch):
    monkeypatch.setattr(driver, "_is_windows", lambda: False)
    monkeypatch.setattr(_compat, "rtlsdr", _fake_librtlsdr(1))

    assert driver.is_missing_driver(_error(-5)) is False


def test_missing_driver_requires_an_enumerated_device(monkeypatch):
    monkeypatch.setattr(driver, "_is_windows", lambda: True)
    monkeypatch.setattr(_compat, "rtlsdr", _fake_librtlsdr(0))

    assert driver.is_missing_driver(_error(-5)) is False


def test_missing_driver_matches_not_found_with_device(monkeypatch):
    monkeypatch.setattr(driver, "_is_windows", lambda: True)
    monkeypatch.setattr(_compat, "rtlsdr", _fake_librtlsdr(1))

    assert driver.is_missing_driver(_error(-5)) is True


def test_missing_driver_ignores_other_libusb_errors(monkeypatch):
    monkeypatch.setattr(driver, "_is_windows", lambda: True)
    monkeypatch.setattr(_compat, "rtlsdr", _fake_librtlsdr(1))

    assert driver.is_missing_driver(_error(-9)) is False


def test_find_helper_honours_override(tmp_path, monkeypatch):
    helper = tmp_path / "wdi-simple.exe"
    helper.write_bytes(b"helper")
    monkeypatch.setenv("GHOSDR_WDI_HELPER", str(helper))

    assert driver.find_helper() == helper


def test_find_helper_prefers_wdi_simple(tmp_path, monkeypatch):
    monkeypatch.delenv("GHOSDR_WDI_HELPER", raising=False)
    zadig = tmp_path / "zadig.exe"
    wdi = tmp_path / "wdi-simple.exe"
    zadig.write_bytes(b"zadig")
    wdi.write_bytes(b"wdi")
    monkeypatch.setattr(driver, "_search_directories", lambda: [tmp_path])

    assert driver.find_helper() == wdi


def test_install_driver_runs_silent_wdi(tmp_path, monkeypatch):
    helper = tmp_path / "wdi-simple.exe"
    helper.write_bytes(b"helper")
    monkeypatch.setattr(driver, "_is_windows", lambda: True)
    monkeypatch.setattr(driver, "find_helper", lambda: helper)
    calls = []
    monkeypatch.setattr(
        driver,
        "_run_elevated",
        lambda path, parameters, *, wait: calls.append((path, parameters, wait)),
    )

    assert driver.install_driver() == "silent"
    assert calls == [(helper, driver._WDI_ARGUMENTS, True)]
    assert "--vid 0x0bda" in driver._WDI_ARGUMENTS
    assert "--pid 0x2838" in driver._WDI_ARGUMENTS
    assert "--iid 0" in driver._WDI_ARGUMENTS
    assert "--type 0" in driver._WDI_ARGUMENTS


def test_install_driver_stages_zadig_with_ini(tmp_path, monkeypatch):
    helper = tmp_path / "zadig.exe"
    helper.write_bytes(b"zadig")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(driver, "_is_windows", lambda: True)
    monkeypatch.setattr(driver, "find_helper", lambda: helper)
    calls = []
    monkeypatch.setattr(
        driver,
        "_run_elevated",
        lambda path, parameters, *, wait: calls.append((path, parameters, wait)),
    )

    assert driver.install_driver() == "interactive"

    staged = tmp_path / "appdata" / "ghosdr" / "driver" / "zadig.exe"
    assert staged.read_bytes() == b"zadig"
    ini = (staged.parent / "zadig.ini").read_text(encoding="utf-8")
    assert "default_driver = 0" in ini
    assert "exit_on_success = true" in ini
    assert calls == [(staged, "", False)]


def test_install_driver_requires_windows(monkeypatch):
    monkeypatch.setattr(driver, "_is_windows", lambda: False)

    with pytest.raises(OSError, match="Windows"):
        driver.install_driver()


def test_install_driver_without_helper_explains_zadig(monkeypatch):
    monkeypatch.setattr(driver, "_is_windows", lambda: True)
    monkeypatch.setattr(driver, "find_helper", lambda: None)

    with pytest.raises(FileNotFoundError, match="Zadig"):
        driver.install_driver()
