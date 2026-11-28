import numpy as np

from ghosdr.meter import gain_hint, meter_values


def test_meter_values_on_empty_block() -> None:
    assert meter_values(np.array([], dtype=np.complex64)) == (-120.0, 0.0)


def test_meter_values_report_relative_level_and_snr() -> None:
    t = np.arange(4096)
    iq = (0.2 * np.exp(1j * 2 * np.pi * 0.05 * t) + 0.01 * np.random.default_rng(0).standard_normal(4096)).astype(
        np.complex64
    )

    dbfs, snr = meter_values(iq)

    assert -30.0 < dbfs < -10.0
    assert snr > 10.0


def test_gain_hint_covers_weak_normal_and_overload() -> None:
    assert "raise gain" in gain_hint(-90.0)
    assert "reasonable" in gain_hint(-45.0)
    assert "reduce gain" in gain_hint(0.0)
