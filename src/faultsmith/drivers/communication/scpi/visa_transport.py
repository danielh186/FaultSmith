# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Optional PyVISA transport for VXI-11, HiSLIP, GPIB, and VISA resources.

:class:`SCPIVISATransport` bridges `PyVISA <https://pyvisa.readthedocs.io>`_
into FaultSmith's :class:`SCPITransport` interface. ``pyvisa`` is imported
lazily on :meth:`~SCPIVISATransport.connect` so FaultSmith's core SCPI stack
keeps zero mandatory external dependencies. Install the optional extra to use
this transport:

.. code-block:: console

    $ uv sync --extra visa
    # or: pip install "faultsmith[visa]"

Prefer the native zero-dependency transports (:class:`SCPISocketTransport`,
:class:`SCPIUSBTMCTransport`, :class:`SCPISerialTransport`) when your
instrument supports raw TCP sockets, Linux ``/dev/usbtmc*``, or USB-serial.
Use :class:`SCPIVISATransport` when you need **VXI-11** (``TCPIP::...::INSTR``),
**HiSLIP** (``TCPIP::...::hislip0::INSTR``), **GPIB**, or vendor VISA drivers
(NI-VISA, Keysight IO Libraries, Rohde & Schwarz VISA).
"""

from __future__ import annotations

__doc_title__ = "SCPI VISA Transport"

import importlib
import sys
import time
from collections.abc import Mapping
from contextlib import suppress
from typing import Protocol, cast, override, runtime_checkable

from faultsmith.core import (
    requires_connection,
    tag_errors,
    validate_int,
    validate_positive_int,
)
from faultsmith.log import fmt

from .errors import SCPIError
from .transport import SCPITransport, SCPITransportKind

#: VISA status code for I/O timeout (``VI_ERROR_TMO`` = ``-1073807339``).
_VI_ERROR_TMO: int = -1073807339

#: Default read chunk size in bytes.
_DEFAULT_CHUNK_SIZE: int = 65536


@runtime_checkable
class _USBDevice(Protocol):
    """Minimal structural protocol matching a ``pyusb`` device handle."""

    def attach_kernel_driver(self, interface: int) -> None:
        """Reattach the OS kernel driver to ``interface``."""


def _extract_pyvisa_usb_device(
    resource: _VISAResource | None,
) -> _USBDevice | None:
    """Return the underlying ``pyusb`` device of a ``pyvisa-py`` USB session, if any.

    Args:
        resource: Open PyVISA resource handle.

    Returns:
        ``usb.core.Device`` instance on Linux ``pyvisa-py`` USB sessions, or
        ``None`` otherwise.
    """
    if sys.platform != "linux" or resource is None:
        return None
    sessions: object = getattr(getattr(resource, "visalib", None), "sessions", None)
    if not isinstance(sessions, Mapping):
        return None
    session: object = sessions.get(getattr(resource, "session", None))
    usb_dev: object = getattr(getattr(session, "interface", None), "usb_dev", None)
    return usb_dev if isinstance(usb_dev, _USBDevice) else None


class _VISAResource(Protocol):
    """Minimal structural protocol matching a PyVISA ``MessageBasedResource``."""

    #: I/O timeout in milliseconds.
    timeout: float | int

    #: Transfer chunk size in bytes.
    chunk_size: int

    #: Optional line terminator string for stream-based VISA resources.
    read_termination: str | None

    def write_raw(self, message: bytes) -> int:
        """Write raw bytes to the VISA resource."""

    def read_raw(self, size: int | None = None) -> bytes:
        """Read raw bytes from the VISA resource."""

    def read_bytes(
        self,
        count: int,
        chunk_size: int | None = None,
        break_on_termchar: bool = False,
    ) -> bytes:
        """Read up to ``count`` raw bytes from the VISA resource."""

    def clear(self) -> None:
        """Issue a VISA / IEEE 488.1 device clear."""

    def read_stb(self) -> int:
        """Read the IEEE 488.2 status byte."""

    def close(self) -> None:
        """Close the VISA resource."""


class _VISAResourceManager(Protocol):
    """Minimal structural protocol matching ``pyvisa.ResourceManager``."""

    def open_resource(self, resource_name: str, **kwargs: object) -> _VISAResource:
        """Open a VISA resource by resource string."""

    def list_resources(self, query: str = ...) -> tuple[str, ...]:
        """List discovered VISA resource strings matching ``query``."""

    def close(self) -> None:
        """Close the resource manager."""


class _PyVISAModule(Protocol):
    """Minimal structural protocol matching the ``pyvisa`` module."""

    def ResourceManager(self, visa_library: str = ...) -> _VISAResourceManager:
        """Create a PyVISA resource manager for ``visa_library``."""


def _import_pyvisa() -> _PyVISAModule:
    """Import ``pyvisa`` lazily with an actionable installation message.

    Returns:
        The imported ``pyvisa`` module.

    Raises:
        ImportError: If the optional ``pyvisa`` package is not installed.
    """
    try:
        return cast(_PyVISAModule, importlib.import_module("pyvisa"))
    except ImportError as err:
        raise ImportError(
            "SCPIVISATransport requires the optional 'visa' extra. "
            'Install it with: pip install "faultsmith[visa]" '
            "(or: uv sync --extra visa)."
        ) from err


def _is_visa_timeout(err: BaseException) -> bool:
    """Return whether ``err`` represents a VISA I/O timeout error.

    Args:
        err: Exception raised by a PyVISA call.

    Returns:
        ``True`` if ``err`` is a :class:`TimeoutError` or carries
        ``error_code == VI_ERROR_TMO``.
    """
    if isinstance(err, TimeoutError):
        return True
    return getattr(err, "error_code", None) == _VI_ERROR_TMO


def list_visa_resources(
    *,
    query: str = "?*::INSTR",
    backend: str = "@py",
) -> tuple[str, ...]:
    """List available VISA resource strings using PyVISA.

    Args:
        query: VISA resource filter expression. Defaults to ``"?*::INSTR"``.
        backend: PyVISA backend selector (``"@py"`` for pure-Python
            ``pyvisa-py``, or ``""`` for the system VISA library). Defaults to
            ``"@py"``.

    Returns:
        Tuple of discovered VISA resource strings.

    Raises:
        ImportError: If ``pyvisa`` is not installed.
    """
    pyvisa = _import_pyvisa()
    rm = pyvisa.ResourceManager(backend)
    try:
        return tuple(rm.list_resources(query))
    finally:
        rm.close()


class SCPIVISATransport(SCPITransport):
    """Optional PyVISA transport for VXI-11, HiSLIP, GPIB, and VISA strings.

    Examples:
        .. code-block:: python

            from faultsmith.drivers.communication.scpi import (
                SCPIClient,
                SCPIVISATransport,
            )

            # VXI-11 / LXI instrument using pure-Python pyvisa-py backend:
            transport = SCPIVISATransport("TCPIP0::192.168.2.157::inst0::INSTR")
            with SCPIClient(transport) as scpi:
                idn = scpi.identify()
    """

    #: Target VISA resource string (e.g. ``"TCPIP0::192.168.2.157::inst0::INSTR"``).
    _resource_name: str

    #: PyVISA backend selector used when creating a resource manager.
    _backend: str

    #: Read chunk size in bytes.
    _chunk_size: int

    #: Caller-supplied ResourceManager, or ``None`` to create/own one on connect.
    _external_rm: _VISAResourceManager | None

    #: Owned ResourceManager created during ``connect()``, or ``None``.
    _owned_rm: _VISAResourceManager | None

    #: Extra keyword arguments forwarded to ``ResourceManager.open_resource()``.
    _open_kwargs: dict[str, object]

    #: Active VISA resource handle, or ``None`` when disconnected.
    _resource: _VISAResource | None

    #: Buffered unread bytes received from the VISA resource.
    _rx_buf: bytearray

    def __init__(
        self,
        resource_name: str,
        *,
        backend: str = "@py",
        timeout: float = 5.0,
        chunk_size: int = _DEFAULT_CHUNK_SIZE,
        resource_manager: _VISAResourceManager | None = None,
        open_kwargs: Mapping[str, object] | None = None,
        label: str | None = None,
    ) -> None:
        """Initialize a PyVISA SCPI transport without opening the resource.

        Args:
            resource_name: Non-empty VISA resource string (for example
                ``"TCPIP0::192.168.2.157::inst0::INSTR"``,
                ``"TCPIP0::192.168.2.157::hislip0::INSTR"``, or
                ``"GPIB0::12::INSTR"``).
            backend: PyVISA backend selector passed to
                ``pyvisa.ResourceManager(backend)`` when ``resource_manager``
                is ``None``. Defaults to ``"@py"`` (pure-Python ``pyvisa-py``).
                Pass ``""`` to use a system NI-VISA / Keysight / R&S library.
            timeout: Default I/O timeout in seconds. Defaults to ``5.0``.
            chunk_size: Transfer chunk size in bytes. Defaults to ``65536``.
            resource_manager: Optional pre-existing ``pyvisa.ResourceManager``
                to reuse (not closed by :meth:`disconnect`). Defaults to None.
            open_kwargs: Optional extra keyword arguments forwarded to
                ``open_resource()``. Defaults to None.
            label: Optional custom structured-log label. Defaults to None.

        Raises:
            ValueError: If ``resource_name`` is empty or ``timeout`` /
                ``chunk_size`` are invalid.
        """
        if not isinstance(resource_name, str) or not resource_name.strip():
            raise ValueError("resource_name must be a non-empty string.")
        self._resource_name = resource_name.strip()
        self._backend = backend
        self._chunk_size = validate_positive_int(chunk_size, "chunk_size")
        self._external_rm = resource_manager
        self._owned_rm = None
        self._open_kwargs = dict(open_kwargs) if open_kwargs is not None else {}
        self._resource = None
        self._rx_buf = bytearray()
        super().__init__(
            timeout=timeout,
            instance_id=self._resource_name,
            label=label,
        )

    @property
    def resource_name(self) -> str:
        """Target VISA resource string."""
        return self._resource_name

    @property
    def backend(self) -> str:
        """PyVISA backend selector (e.g. ``"@py"`` or ``""``)."""
        return self._backend

    @property
    @override
    def is_connected(self) -> bool:
        return self._resource is not None

    @property
    @override
    def endpoint(self) -> str:
        return self._resource_name

    @property
    @override
    def transport_kind(self) -> SCPITransportKind:
        return "visa"

    @override
    def _apply_timeout(self, timeout: float) -> None:
        if self._resource is not None:
            self._resource.timeout = max(1, round(timeout * 1000))

    @tag_errors
    @override
    def connect(self) -> None:
        if self._resource is not None:
            return
        self._logger.debug("Opening VISA resource %s", self._resource_name)
        rm = self._external_rm
        owned_rm: _VISAResourceManager | None = None
        if rm is None:
            pyvisa = _import_pyvisa()
            owned_rm = pyvisa.ResourceManager(self._backend)
            rm = owned_rm
        resource: _VISAResource | None = None
        try:
            resource = rm.open_resource(self._resource_name, **self._open_kwargs)
            resource.timeout = max(1, round(self._timeout * 1000))
            resource.chunk_size = self._chunk_size
        except Exception as err:
            if resource is not None:
                with suppress(Exception):
                    resource.close()
            if owned_rm is not None:
                with suppress(Exception):
                    owned_rm.close()
            if _is_visa_timeout(err):
                raise TimeoutError(
                    f"Timed out opening VISA resource {self._resource_name}."
                ) from err
            if isinstance(err, (ImportError, ValueError)):
                raise
            raise SCPIError(
                f"Failed to open VISA resource {self._resource_name}: {err}"
            ) from err
        self._rx_buf.clear()
        self._owned_rm = owned_rm
        self._resource = resource
        self._logger.info(fmt.State("disconnected", "connected"))

    @tag_errors
    @override
    def disconnect(self) -> None:
        resource = self._resource
        owned_rm = self._owned_rm
        self._resource = None
        self._owned_rm = None
        self._rx_buf.clear()
        if resource is None and owned_rm is None:
            return
        usb_dev = _extract_pyvisa_usb_device(resource)
        try:
            if resource is not None:
                resource.close()
        finally:
            if owned_rm is not None:
                owned_rm.close()
            if usb_dev is not None:
                with suppress(Exception):
                    usb_dev.attach_kernel_driver(0)
        self._logger.info(fmt.State("connected", "disconnected"))

    @requires_connection
    @override
    def write_raw(self, data: bytes) -> None:
        if not data:
            raise ValueError("data must not be empty.")
        assert self._resource is not None
        self._resource.timeout = max(1, round(self._timeout * 1000))
        self._logger.debug(fmt.Tx(data))
        try:
            self._resource.write_raw(data)
        except Exception as err:
            if _is_visa_timeout(err):
                raise TimeoutError(
                    f"Timed out writing to VISA resource after {self._timeout}s."
                ) from err
            raise SCPIError(
                f"VISA write failed on {self._resource_name}: {err}"
            ) from err

    def _is_stream_resource(self) -> bool:
        """Return whether :attr:`_resource_name` is a stream-oriented VISA resource.

        ``TCPIP::...::SOCKET`` and ``ASRL::...::INSTR`` links have no protocol
        EOM signal, so PyVISA needs explicit ``read_termination`` for line
        reads and exact-count ``read_bytes()`` for binary block reads.

        Returns:
            ``True`` for ``::SOCKET`` or ``ASRL`` resources, ``False`` otherwise.
        """
        upper = self._resource_name.upper()
        return upper.endswith("::SOCKET") or upper.startswith("ASRL")

    def _read_chunk(
        self,
        deadline: float,
        timeout_s: float,
        *,
        exact_count: int | None = None,
        line_terminator: bytes | None = None,
    ) -> bytes:
        """Read one raw chunk/message from the VISA resource within ``deadline``.

        Args:
            deadline: Monotonic deadline timestamp in seconds.
            timeout_s: Original timeout duration for error messages.
            exact_count: Optional exact byte count to request via
                ``read_bytes()`` on stream-based VISA resources. Defaults to None.
            line_terminator: Optional line terminator bytes for stream-based
                VISA resources. Defaults to None.

        Returns:
            Non-empty chunk of received bytes.

        Raises:
            TimeoutError: If the VISA read times out.
            SCPIError: If the VISA resource fails or returns empty data.
        """
        assert self._resource is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                f"Timed out waiting for VISA response after {timeout_s}s."
            )
        self._resource.timeout = max(1, round(remaining * 1000))
        is_stream = self._is_stream_resource()
        try:
            if is_stream and exact_count is not None:
                self._resource.read_termination = None
                chunk = self._resource.read_bytes(exact_count, break_on_termchar=False)
            elif is_stream and line_terminator is not None:
                self._resource.read_termination = line_terminator.decode("latin-1")
                chunk = self._resource.read_raw(self._chunk_size)
            else:
                chunk = self._resource.read_raw(self._chunk_size)
        except Exception as err:
            if _is_visa_timeout(err):
                raise TimeoutError(
                    f"Timed out waiting for VISA response after {timeout_s}s."
                ) from err
            raise SCPIError(
                f"VISA read failed on {self._resource_name}: {err}"
            ) from err
        if not chunk:
            raise SCPIError(f"VISA resource {self._resource_name} returned empty read.")
        return chunk

    @requires_connection
    @override
    def read_line(
        self,
        *,
        terminator: bytes = b"\n",
        timeout: float | None = None,
    ) -> bytes:
        if not terminator:
            raise ValueError("terminator must not be empty.")
        effective_timeout = self._resolve_timeout(timeout)
        deadline = time.monotonic() + effective_timeout
        while True:
            idx = self._rx_buf.find(terminator)
            if idx != -1:
                line = bytes(self._rx_buf[:idx])
                del self._rx_buf[: idx + len(terminator)]
                self._logger.debug(fmt.Rx(line))
                return line
            chunk = self._read_chunk(
                deadline, effective_timeout, line_terminator=terminator
            )
            self._rx_buf.extend(chunk)

    @requires_connection
    @override
    def read_exact(self, size: int, *, timeout: float | None = None) -> bytes:
        validate_int(size, "size", min_value=0)
        if size == 0:
            return b""
        effective_timeout = self._resolve_timeout(timeout)
        deadline = time.monotonic() + effective_timeout
        while len(self._rx_buf) < size:
            needed = size - len(self._rx_buf)
            chunk = self._read_chunk(deadline, effective_timeout, exact_count=needed)
            self._rx_buf.extend(chunk)
        data = bytes(self._rx_buf[:size])
        del self._rx_buf[:size]
        self._logger.debug(fmt.Rx(data))
        return data

    @override
    def _consume_trailing_terminator(self, terminator: bytes, deadline: float) -> None:
        if self._rx_buf.startswith(terminator):
            del self._rx_buf[: len(terminator)]
            return
        # On stream-oriented VISA links (::SOCKET, ASRL) the trailing newline
        # after a binary block stays in the socket buffer if read_bytes() read
        # the exact payload length, so consume it like a byte stream.
        if self._is_stream_resource():
            super()._consume_trailing_terminator(terminator, deadline)

    @requires_connection
    @override
    def clear(self) -> None:
        assert self._resource is not None
        self._rx_buf.clear()
        try:
            self._resource.clear()
        except Exception as err:
            raise SCPIError(
                f"VISA clear failed on {self._resource_name}: {err}"
            ) from err

    @requires_connection
    def read_status_byte(self) -> int:
        """Read the IEEE 488.2 Status Byte (STB) via VISA ``read_stb()``.

        Returns:
            Status byte value in ``0..255``.

        Raises:
            SCPIError: If the VISA backend rejects ``read_stb()``.
        """
        assert self._resource is not None
        try:
            return int(self._resource.read_stb())
        except Exception as err:
            raise SCPIError(
                f"VISA read_stb failed on {self._resource_name}: {err}"
            ) from err


__all__ = [
    "SCPIVISATransport",
    "list_visa_resources",
]
