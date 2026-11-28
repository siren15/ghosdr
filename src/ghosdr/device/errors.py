class NoDeviceFound(Exception):
    """When no devices are found"""

    def __init__(self, index: int | None = None) -> None:
        self.index = index
        super().__init__(
            f"No RTL-SDR device at index {index}"
            if index is not None
            else "No RTL-SDR device found"
        )


class UnableToConnect(Exception):
    """Raised when a connection to an RTL-SDR device cannot be established."""

    def __init__(
        self, index: int | None = None, cause: Exception | None = None
    ) -> None:
        self.index = index
        self.cause = cause
        message = (
            f"Unable to connect to RTL-SDR device at index {index}"
            if index is not None
            else "Unable to connect to RTL-SDR device"
        )
        if cause is not None:
            message += f": {cause}"
        super().__init__(message)
