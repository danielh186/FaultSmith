# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit and contract tests for :class:`SCPISerialTransport`."""

from __future__ import annotations

from collections.abc import Callable
from typing import override

import pytest

from faultsmith.drivers.communication.scpi import SCPISerialTransport
from faultsmith.drivers.communication.serial.serial_base import SerialInterface
from faultsmith.log import fmt
from faultsmith.log.testing import LogCapture
from tests.contracts.scpi_transport_contract import SCPITransportContractTests


class _FakeSerial(SerialInterface):
    """Minimal in-memory :class:`SerialInterface` for adapter unit tests."""

    def __init__(self) -> None:
        """Initialize a disconnected fake serial interface."""
        self.tx = bytearray()
        self.rx = bytearray()
        self.write_timeouts: list[float] = []
        self._hw_open = False
        super().__init__(
            port="/dev/ttyFAKE0",
            baudrate=115200,
            read_timeout=0.5,
            write_timeout=0.5,
            use_rx_thread=False,
        )

    @override
    def _hardware_connect(self) -> None:
        self._hw_open = True

    @override
    def _hardware_disconnect(self) -> None:
        self._hw_open = False
        self.rx.clear()

    @override
    def _hardware_is_connected(self) -> bool:
        return self._hw_open

    @override
    def _hardware_write(self, data: bytes, timeout: float = 0.0) -> int:
        self.write_timeouts.append(timeout)
        self.tx.extend(data)
        return len(data)

    @override
    def _hardware_read(self, num: int | None = None, timeout: float = 0.0) -> bytes:
        _ = timeout
        count = len(self.rx) if num is None else num
        chunk = bytes(self.rx[:count])
        del self.rx[:count]
        return chunk

    @override
    def _hardware_in_waiting(self) -> int:
        return len(self.rx)

    @override
    def _hardware_out_waiting(self) -> int:
        return 0

    @override
    def _hardware_flush_input(self) -> None:
        self.rx.clear()

    @override
    def _hardware_flush_output(self) -> None:
        pass


@pytest.fixture
def fake_serial() -> _FakeSerial:
    """Return a disconnected :class:`_FakeSerial` fixture.

    Returns:
        Fake serial interface instance.
    """
    return _FakeSerial()


class TestSCPISerialTransportContract(SCPITransportContractTests):
    """Contract tests executed against :class:`SCPISerialTransport`."""

    @pytest.fixture
    def scpi_transport(self, fake_serial: _FakeSerial) -> SCPISerialTransport:
        """Return a disconnected :class:`SCPISerialTransport`.

        Args:
            fake_serial: Fake serial interface fixture.

        Returns:
            Serial SCPI transport adapter.
        """
        return SCPISerialTransport(fake_serial, timeout=0.5)

    @pytest.fixture
    def stage_rx(self, fake_serial: _FakeSerial) -> Callable[[bytes], None]:
        """Return helper staging inbound serial bytes.

        Args:
            fake_serial: Fake serial interface fixture.

        Returns:
            Callable staging inbound bytes.
        """
        return fake_serial.rx.extend

    @pytest.fixture
    def drain_tx(self, fake_serial: _FakeSerial) -> Callable[[], bytes]:
        """Return helper draining transmitted serial bytes.

        Args:
            fake_serial: Fake serial interface fixture.

        Returns:
            Callable returning transmitted bytes.
        """

        def _drain() -> bytes:
            data = bytes(fake_serial.tx)
            fake_serial.tx.clear()
            return data

        return _drain


class TestSCPISerialTransportSpecifics:
    """Serial-adapter-specific metadata and timeout tests."""

    def test_metadata_and_timeouts(self, fake_serial: _FakeSerial) -> None:
        """Verify endpoint, kind, and timeouts on short serial reads.

        Args:
            fake_serial: Fake serial interface fixture.
        """
        t = SCPISerialTransport(fake_serial, timeout=0.05)
        assert t.serial is fake_serial
        assert t.transport_kind == "serial"
        assert t.endpoint == "serial:/dev/ttyFAKE0"

        with t:
            with pytest.raises(TimeoutError):
                t.read_line()
            with pytest.raises(TimeoutError):
                t.read_exact(4)

    def test_logging_avoids_duplicate_tx_rx_and_uses_state_transitions(
        self, fake_serial: _FakeSerial
    ) -> None:
        """Verify ``SCPISerialTransport`` adopts ``serial`` and avoids duplicate Tx/Rx.

        Args:
            fake_serial: Fake serial interface fixture.
        """
        t = SCPISerialTransport(fake_serial, timeout=0.5)
        assert fake_serial._logger.source == (
            "SCPISerialTransport(/dev/ttyFAKE0) > _FakeSerial(/dev/ttyFAKE0)"
        )
        with LogCapture(logger_name="") as logs:
            with t:
                fake_serial.rx.extend(b"OK\n")
                t.write_raw(b"*IDN?\n")
                assert t.read_line() == b"OK"

        states = [r.msg for r in logs.find(message_type=fmt.State)]
        assert states == [
            fmt.State("disconnected", "connected"),
            fmt.State("connected", "disconnected"),
        ]
        logs.assert_logged(message_type=fmt.Tx, count=1)
        logs.assert_logged(message_type=fmt.Rx, count=1)

    def test_write_raw_forwards_transport_timeout(
        self, fake_serial: _FakeSerial
    ) -> None:
        """Verify ``write_raw()`` forwards ``self.timeout`` to ``serial.write()``.

        Args:
            fake_serial: Fake serial interface fixture.
        """
        with SCPISerialTransport(fake_serial, timeout=12.5) as t:
            t.write_raw(b"*IDN?\n")
            t.timeout = 30.0
            t.write_raw(b"*OPC?\n")

        assert fake_serial.write_timeouts == [12.5, 30.0]
