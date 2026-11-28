from attrs import define

from ._compat import RtlSdr
from .errors import NoDeviceFound, UnableToConnect


@define
class SDRController:
    def get_devices(self):
        return [
            RtlSdr.get_device_index_by_serial(d)  # ty: ignore[unresolved-attribute]
            for d in RtlSdr.get_device_serial_addresses()  # ty: ignore[unresolved-attribute]
        ]

    def get_device(self, index: int) -> int:
        """Return the serial address of the RTL-SDR device at ``index``.

        Parameters
        ----------
        index : int
            Device index to look up.

        Returns
        -------
        str
            Serial address of the device at ``index``.

        Raises
        ------
        NoDeviceFound
            If no device exists at ``index``.
        """
        devices = self.get_devices()
        for d in devices:
            if d == index:
                return int(d)
        raise NoDeviceFound(index)

    def connect_to_device(self, index: int = 0) -> RtlSdr:
        device = self.get_device(index)
        try:
            return RtlSdr(device)  # ty: ignore[call-non-callable]
        except Exception as e:  # noqa: BLE001
            raise UnableToConnect(index, e)
