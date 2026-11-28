"""rtlsdr import shim for librtlsdr builds lacking optional APIs."""

import ctypes

# pyrtlsdr requires these unconditionally; distro osmocom builds omit them.
_MISSING_APIS = {
    "rtlsdr_set_dithering",
    "rtlsdr_set_gpio_output",
    "rtlsdr_set_gpio_input",
    "rtlsdr_set_gpio_bit",
    "rtlsdr_get_gpio_bit",
    "rtlsdr_set_gpio_byte",
    "rtlsdr_get_gpio_byte",
    "rtlsdr_set_gpio_status",
}


class _CompatCDLL(ctypes.CDLL):
    def __getattr__(self, name: str):
        if name in _MISSING_APIS:
            noop = ctypes.CFUNCTYPE(ctypes.c_int)(lambda *args: 0)
            noop.restype = ctypes.c_int
            return noop
        return super().__getattr__(name)


def _load_rtlsdr():
    original = ctypes.CDLL
    ctypes.CDLL = _CompatCDLL
    try:
        import rtlsdr
    finally:
        ctypes.CDLL = original
    return rtlsdr


rtlsdr = _load_rtlsdr()
RtlSdr = rtlsdr.RtlSdr
