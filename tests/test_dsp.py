import numpy as np

from ghosdr.plane.adsb import decode_adsb
from ghosdr.spectrum import spectrum

_MESSAGE = "8D406B902015A678D4D220AA4BDA"


def _ads_b_iq() -> np.ndarray:
    bits = np.unpackbits(np.frombuffer(bytes.fromhex(_MESSAGE), dtype=np.uint8))
    half_bits = [1, 0, 1, 0, 0, 0, 0, 1] + [0] * 8
    for bit in bits:
        half_bits += [1, 0] if bit else [0, 1]
    iq = np.zeros(4000, dtype=np.complex64)
    iq[100:100 + len(half_bits)][np.array(half_bits, dtype=bool)] = 1
    return iq


def test_decode_adsb() -> None:
    messages = decode_adsb(_ads_b_iq())
    assert messages[0]["icao"] == "406B90"
    assert messages[0]["callsign"] == "EZY85MH"


def test_spectrum_decimates() -> None:
    mhz, db = spectrum(np.ones(8192, dtype=np.complex64), 1090e6, 2e6, max_points=100)
    assert len(mhz) == len(db) <= 100
