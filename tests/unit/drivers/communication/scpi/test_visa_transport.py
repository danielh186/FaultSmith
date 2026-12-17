# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit and contract tests for :class:`SCPIVISATransport`."""

from __future__ import annotations

import types
from collections.abc import Callable
from typing import NoReturn

import pytest

from faultsmith.drivers.communication.scpi import (
    SCPIError,
    SCPIVISATransport,
    encode_binary_block,
    list_visa_resources,
)
from faultsmith.drivers.communication.scpi import visa_transport as visa_mod
from tests.contracts.scpi_transport_contract import SCPITransportContractTests


class _FakeVisaIOError(Exception):
    """Fake ``pyvisa.errors.VisaIOError`` carrying a VISA status code."""

    def __init__(self, error_code: int, message: str = "VISA error") -> None:
        """Initialize the fake VISA I/O error.

        Args:
            error_code: Numeric VISA status code.
            message: Human-readable message. Defaults to ``"VISA error"``.
        """
        self.error_code = error_code
        super().__init__(message)


class _FakeVISAResource:
    """In-memory mock of a PyVISA ``MessageBasedResource``."""

    def __init__(self) -> None:
        """Initialize the fake VISA resource."""
        self.timeout: float | int = 5000
        self.chunk_size: int = 65536
        self.read_termination: str | None = None
        self.tx = bytearray()
        self.rx = bytearray()
        self.closed = False
        self.clear_calls = 0
        self.status_byte = 0x40
        self.next_write_error: Exception | None = None
        self.next_read_error: Exception | None = None
        self.next_clear_error: Exception | None = None
        self.next_stb_error: Exception | None = None
        self.session: int | None = None
        self.visalib: object = None

    def write_raw(self, message: bytes) -> int:
        """Record written bytes or raise a staged error.

        Args:
            message: Raw bytes to write.

        Returns:
            Number of bytes written.
        """
        if self.next_write_error is not None:
            err = self.next_write_error
            self.next_write_error = None
            raise err
        self.tx.extend(message)
        return len(message)

    def read_raw(self, size: int | None = None) -> bytes:
        """Return buffered bytes or raise a VISA timeout error when empty.

        Args:
            size: Optional maximum bytes to read. Defaults to None.

        Returns:
            Chunk of buffered bytes.
        """
        if self.next_read_error is not None:
            err = self.next_read_error
            self.next_read_error = None
            raise err
        if not self.rx:
            raise _FakeVisaIOError(visa_mod._VI_ERROR_TMO, "Timeout expired")
        count = len(self.rx) if size is None else size
        chunk = bytes(self.rx[:count])
        del self.rx[:count]
        return chunk

    def read_bytes(
        self,
        count: int,
        chunk_size: int | None = None,
        break_on_termchar: bool = False,
    ) -> bytes:
        """Return up to ``count`` buffered bytes or raise a VISA timeout error.

        Args:
            count: Number of bytes to read.
            chunk_size: Unused compatibility parameter. Defaults to None.
            break_on_termchar: Unused compatibility parameter. Defaults to False.

        Returns:
            Chunk of buffered bytes.
        """
        _ = (chunk_size, break_on_termchar)
        return self.read_raw(count)

    def clear(self) -> None:
        """Clear inbound buffer and count calls."""
        if self.next_clear_error is not None:
            err = self.next_clear_error
            self.next_clear_error = None
            raise err
        self.rx.clear()
        self.clear_calls += 1

    def read_stb(self) -> int:
        """Return the simulated status byte.

        Returns:
            Status byte integer.
        """
        if self.next_stb_error is not None:
            err = self.next_stb_error
            self.next_stb_error = None
            raise err
        return self.status_byte

    def close(self) -> None:
        """Mark the resource closed."""
        self.closed = True


class _FakeResourceManager:
    """In-memory mock of ``pyvisa.ResourceManager``."""

    def __init__(self, resource: _FakeVISAResource) -> None:
        """Initialize the fake resource manager.

        Args:
            resource: Fake resource returned by :meth:`open_resource`.
        """
        self.resource = resource
        self.opened: list[tuple[str, dict[str, object]]] = []
        self.resources: tuple[str, ...] = (
            "TCPIP0::192.168.2.157::inst0::INSTR",
            "USB0::0x1AB1::0x044C::DHO9A256548559::INSTR",
        )
        self.closed = False
        self.next_open_error: Exception | None = None

    def open_resource(self, resource_name: str, **kwargs: object) -> _FakeVISAResource:
        """Return the fake resource or raise a staged open error.

        Args:
            resource_name: VISA resource string.
            **kwargs: Extra open options.

        Returns:
            Fake VISA resource.
        """
        self.opened.append((resource_name, kwargs))
        if self.next_open_error is not None:
            err = self.next_open_error
            self.next_open_error = None
            raise err
        return self.resource

    def list_resources(self, query: str = "?*::INSTR") -> tuple[str, ...]:
        """Return configured resource list.

        Args:
            query: Unused filter expression. Defaults to ``"?*::INSTR"``.

        Returns:
            Tuple of resource strings.
        """
        _ = query
        return self.resources

    def close(self) -> None:
        """Mark the resource manager closed."""
        self.closed = True


@pytest.fixture
def fake_visa_pair() -> tuple[_FakeResourceManager, _FakeVISAResource]:
    """Return a paired fake resource manager and fake resource.

    Returns:
        Tuple ``(resource_manager, resource)``.
    """
    resource = _FakeVISAResource()
    return _FakeResourceManager(resource), resource


class TestSCPIVISATransportContract(SCPITransportContractTests):
    """Contract tests executed against :class:`SCPIVISATransport`."""

    @pytest.fixture
    def scpi_transport(
        self, fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource]
    ) -> SCPIVISATransport:
        """Return a disconnected :class:`SCPIVISATransport` using the fake RM.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.

        Returns:
            Disconnected VISA transport.
        """
        rm, _ = fake_visa_pair
        return SCPIVISATransport(
            "TCPIP0::192.168.2.157::inst0::INSTR",
            timeout=1.0,
            resource_manager=rm,
        )

    @pytest.fixture
    def stage_rx(
        self, fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource]
    ) -> Callable[[bytes], None]:
        """Return helper staging inbound bytes on the fake VISA resource.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.

        Returns:
            Callable staging inbound bytes.
        """
        _, resource = fake_visa_pair
        return resource.rx.extend

    @pytest.fixture
    def drain_tx(
        self, fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource]
    ) -> Callable[[], bytes]:
        """Return helper draining transmitted bytes from the fake VISA resource.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.

        Returns:
            Callable returning transmitted bytes.
        """
        _, resource = fake_visa_pair

        def _drain() -> bytes:
            data = bytes(resource.tx)
            resource.tx.clear()
            return data

        return _drain


class TestSCPIVISATransportSpecifics:
    """VISA-specific lazy import, error translation, lifecycle, and STB tests."""

    def test_constructor_validation_and_metadata(self) -> None:
        """Verify validation and read-only metadata properties."""
        t = SCPIVISATransport(" TCPIP0::192.168.2.157::inst0::INSTR ", backend="")
        assert t.resource_name == "TCPIP0::192.168.2.157::inst0::INSTR"
        assert t.endpoint == "TCPIP0::192.168.2.157::inst0::INSTR"
        assert t.backend == ""
        assert t.transport_kind == "visa"

        with pytest.raises(ValueError, match="resource_name"):
            SCPIVISATransport("   ")

    def test_missing_pyvisa_raises_helpful_import_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Verify missing ``pyvisa`` produces an actionable ``ImportError``.

        Args:
            monkeypatch: Pytest monkeypatch fixture.
        """

        def _missing(name: str) -> NoReturn:
            raise ImportError(f"No module named {name!r}")

        monkeypatch.setattr(visa_mod.importlib, "import_module", _missing)
        t = SCPIVISATransport("TCPIP0::192.168.2.157::inst0::INSTR")
        with pytest.raises(ImportError, match=r"faultsmith\[visa\]"):
            t.connect()
        with pytest.raises(ImportError, match=r"faultsmith\[visa\]"):
            list_visa_resources()

    def test_owned_resource_manager_created_and_closed(
        self,
        fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Verify lazy ``pyvisa.ResourceManager`` ownership and ``list_visa_resources``.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.
            monkeypatch: Pytest monkeypatch fixture.
        """
        rm, resource = fake_visa_pair
        backends: list[str] = []

        def _make_rm(backend: str = "") -> _FakeResourceManager:
            backends.append(backend)
            return rm

        fake_module = types.SimpleNamespace(ResourceManager=_make_rm)
        monkeypatch.setattr(visa_mod, "_import_pyvisa", lambda: fake_module)

        found = list_visa_resources(backend="@py")
        assert found == rm.resources
        assert rm.closed is True
        rm.closed = False

        t = SCPIVISATransport(
            "TCPIP0::192.168.2.157::inst0::INSTR",
            backend="@py",
            timeout=2.5,
            open_kwargs={"send_end": True},
        )
        with t:
            assert backends[-1] == "@py"
            assert rm.opened[-1] == (
                "TCPIP0::192.168.2.157::inst0::INSTR",
                {"send_end": True},
            )
            assert resource.timeout == 2500
            t.timeout = 4.0
            assert resource.timeout == 4000
            assert t.read_status_byte() == 0x40
        assert resource.closed is True
        assert rm.closed is True

    def test_external_resource_manager_not_closed_on_disconnect(
        self, fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource]
    ) -> None:
        """Verify caller-owned ``resource_manager`` stays open on disconnect.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.
        """
        rm, resource = fake_visa_pair
        with SCPIVISATransport(
            "TCPIP0::192.168.2.157::inst0::INSTR", resource_manager=rm
        ):
            pass
        assert resource.closed is True
        assert rm.closed is False

    def test_error_translation_for_timeout_and_visa_errors(
        self, fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource]
    ) -> None:
        """Verify VISA timeouts map to ``TimeoutError`` and others to ``SCPIError``.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.
        """
        rm, resource = fake_visa_pair
        rm.next_open_error = _FakeVisaIOError(visa_mod._VI_ERROR_TMO, "Open timeout")
        t = SCPIVISATransport(
            "TCPIP0::192.168.2.157::inst0::INSTR", resource_manager=rm
        )
        with pytest.raises(TimeoutError, match="opening VISA"):
            t.connect()

        rm.next_open_error = _FakeVisaIOError(-1073807343, "Not found")
        with pytest.raises(SCPIError, match="Failed to open VISA"):
            t.connect()

        with t:
            with pytest.raises(TimeoutError):
                t.read_line()

            resource.next_read_error = _FakeVisaIOError(-1073807298, "IO error")
            with pytest.raises(SCPIError, match="VISA read failed"):
                t.read_line()

            resource.next_write_error = _FakeVisaIOError(
                visa_mod._VI_ERROR_TMO, "Write timeout"
            )
            with pytest.raises(TimeoutError):
                t.write_raw(b"*IDN?\n")

            resource.next_write_error = _FakeVisaIOError(-1073807298, "IO error")
            with pytest.raises(SCPIError, match="VISA write failed"):
                t.write_raw(b"*IDN?\n")

            resource.next_clear_error = _FakeVisaIOError(-1073807298, "Clear error")
            with pytest.raises(SCPIError, match="VISA clear failed"):
                t.clear()

            resource.next_stb_error = _FakeVisaIOError(-1073807298, "STB error")
            with pytest.raises(SCPIError, match="VISA read_stb failed"):
                t.read_status_byte()

    def test_binary_block_without_trailing_newline_does_not_re_read(
        self, fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource]
    ) -> None:
        r"""Verify binary blocks without trailing ``\n`` do not trigger extra reads.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.
        """
        rm, resource = fake_visa_pair
        payload = b"\xde\xad\xbe\xef"
        with SCPIVISATransport(
            "TCPIP0::192.168.2.157::inst0::INSTR", resource_manager=rm
        ) as t:
            resource.rx.extend(encode_binary_block(payload))
            assert t.read_binary_block() == payload

    def test_socket_stream_resource_sets_read_termination_and_uses_read_bytes(
        self, fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource]
    ) -> None:
        """Verify ``::SOCKET`` VISA resources handle line and binary reads cleanly.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.
        """
        rm, resource = fake_visa_pair
        payload = b"\x00\n\r\n\xffPNG"
        with SCPIVISATransport(
            "TCPIP0::192.168.2.157::5555::SOCKET", resource_manager=rm
        ) as t:
            resource.rx.extend(b"RIGOL,DHO924,SN1,00.01\n")
            assert t.read_line() == b"RIGOL,DHO924,SN1,00.01"
            assert resource.read_termination == "\n"

            resource.rx.extend(encode_binary_block(payload) + b"\nNEXT\n")
            assert t.read_binary_block() == payload
            assert resource.read_termination is None
            assert t.read_line() == b"NEXT"

    def test_disconnect_reattaches_linux_usb_kernel_driver(
        self,
        fake_visa_pair: tuple[_FakeResourceManager, _FakeVISAResource],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Verify ``disconnect()`` reattaches the Linux kernel driver on USB sessions.

        Args:
            fake_visa_pair: Paired fake resource manager and resource.
            monkeypatch: Pytest monkeypatch fixture.
        """

        class _FakeUSBDev:
            def __init__(self) -> None:
                self.reattached = 0

            def attach_kernel_driver(self, intf: int) -> None:
                assert intf == 0
                self.reattached += 1

        rm, resource = fake_visa_pair
        usb_dev = _FakeUSBDev()
        resource.session = 42
        resource.visalib = types.SimpleNamespace(
            sessions={
                42: types.SimpleNamespace(
                    interface=types.SimpleNamespace(usb_dev=usb_dev)
                )
            }
        )
        monkeypatch.setattr(visa_mod.sys, "platform", "linux")

        with SCPIVISATransport(
            "USB0::0x1AB1::0x044C::DHO9A256548559::INSTR", resource_manager=rm
        ):
            pass
        assert usb_dev.reattached == 1

    def test_connect_closes_resource_if_configuration_fails(self) -> None:
        """Verify an opened VISA resource is closed if post-open setup raises."""

        class _FailingChunkResource(_FakeVISAResource):
            def __init__(self) -> None:
                self._fail_chunk = False
                super().__init__()
                self._fail_chunk = True

            @property
            def chunk_size(self) -> int:
                return 65536

            @chunk_size.setter
            def chunk_size(self, value: int) -> None:
                _ = value
                if self._fail_chunk:
                    raise RuntimeError("unsupported chunk_size")

        resource = _FailingChunkResource()
        rm = _FakeResourceManager(resource)
        t = SCPIVISATransport(
            "TCPIP0::192.168.2.157::inst0::INSTR", resource_manager=rm
        )
        with pytest.raises(SCPIError, match="unsupported chunk_size"):
            t.connect()
        assert resource.closed is True
        assert rm.closed is False
        assert not t.is_connected
