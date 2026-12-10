# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Unit tests for :mod:`faultsmith.log.logger`."""

from __future__ import annotations

import copy
import logging
import pickle
import sys
from typing import Any

import pytest

from faultsmith.log import (
    LogCapture,
    SourceLink,
    SourceLogger,
    get_logger,
    record_link_chain,
    record_source,
)


class _TtyDriver:
    """Simulated low-level transport driver."""

    #: Per-instance logger adapter.
    _logger: SourceLogger

    def __init__(
        self,
        port: str,
        *,
        parent: SourceLogger | None | str = "auto",
    ) -> None:
        """Initialize the simulated driver.

        Args:
            port: Serial device path.
            parent: Parent mode passed to :func:`get_logger`. Defaults to ``"auto"``.
        """
        if parent == "auto":
            self._logger = get_logger(
                self,
                instance_id=port,
                logger_name="faultsmith.drivers.tty",
            )
        elif parent is None or isinstance(parent, SourceLogger):
            self._logger = get_logger(
                self,
                instance_id=port,
                logger_name="faultsmith.drivers.tty",
                parent=parent,
            )


class _Device:
    """Simulated hardware device owning a transport driver."""

    #: Per-instance logger adapter.
    _logger: SourceLogger

    #: Owned low-level driver.
    driver: _TtyDriver

    def __init__(self, port: str, *, name: str | None = None) -> None:
        """Initialize the simulated device.

        Args:
            port: Serial device path.
            name: Optional display name, rendered as the custom label
                ``_Device(<name>)`` instead of the port. Defaults to ``None``.
        """
        self._logger = get_logger(
            self,
            instance_id=port,
            label=f"_Device({name})" if name else None,
            logger_name="faultsmith.devices.shouter",
        )
        self.driver = _TtyDriver(port)


class _Campaign:
    """Simulated top-level runner opting out of parenting."""

    #: Per-instance logger adapter.
    _logger: SourceLogger

    #: Owned device instance.
    device: _Device

    def __init__(self, name: str) -> None:
        """Initialize the simulated campaign.

        Args:
            name: Campaign identifier.
        """
        self._logger = get_logger(
            self,
            instance_id=name,
            logger_name="faultsmith.campaign",
            can_parent=False,
        )
        self.device = _Device("/dev/ttyUSB0", name="left")


def test_auto_parent_chain_and_can_parent_opt_out() -> None:
    """Verify auto-parenting links devices to drivers while skipping campaign."""
    campaign = _Campaign("sweep-1")

    assert campaign._logger.source == "_Campaign(sweep-1)"
    assert campaign.device._logger.source == "_Device(left)"
    assert (
        campaign.device.driver._logger.source
        == "_Device(left) > _TtyDriver(/dev/ttyUSB0)"
    )


def test_can_parent_false_breaks_stack_walk_inside_outer_owner() -> None:
    """Verify ``can_parent=False`` stops the stack walk at the orchestrator."""

    class _Session:
        """Simulated outer owner that constructs a ``can_parent=False`` campaign."""

        #: Per-instance logger adapter.
        _logger: SourceLogger

        #: Nested campaign opting out of parenting.
        campaign: _Campaign

        def __init__(self) -> None:
            """Initialize the session and its nested campaign."""
            self._logger = get_logger(self, instance_id="s")
            self.campaign = _Campaign("sweep-1")

    session = _Session()

    assert session._logger.source == "_Session(s)"
    assert session.campaign._logger.source == "_Session(s) > _Campaign(sweep-1)"
    assert session.campaign.device._logger.source == "_Device(left)"
    assert [link.obj for link in session.campaign.device._logger.link_chain] == [
        session.campaign.device
    ]
    assert (
        session.campaign.device.driver._logger.source
        == "_Device(left) > _TtyDriver(/dev/ttyUSB0)"
    )


def test_label_overrides_instance_and_bare_class_name_fallback() -> None:
    """Verify source label precedence: label > instance_id > bare class name."""

    class _Bare:
        def __init__(self) -> None:
            self._logger = get_logger(self, parent=None)

    bare = _Bare()
    assert bare._logger.source == "_Bare"
    assert bare._logger.logger.name == _Bare.__module__

    dev = _Device("/dev/ttyUSB1", name="right")
    assert dev._logger.source == "_Device(right)"

    dev_no_name = _Device("/dev/ttyUSB2")
    assert dev_no_name._logger.source == "_Device(/dev/ttyUSB2)"


def test_explicit_parent_override_and_none_opt_out() -> None:
    """Verify explicit ``parent=None`` and explicit ``SourceLogger`` parenting."""
    owner = _Device("/dev/ttyUSB0", name="primary")
    detached = _TtyDriver("/dev/ttyUSB9", parent=None)
    reparented = _TtyDriver("/dev/ttyUSB9", parent=owner._logger)

    assert detached._logger.source == "_TtyDriver(/dev/ttyUSB9)"
    assert reparented._logger.source == "_Device(primary) > _TtyDriver(/dev/ttyUSB9)"


def test_no_per_instance_logger_dict_leak() -> None:
    """Verify creating many instances reuses one module logger without leaking."""
    before = set(logging.Logger.manager.loggerDict)
    devices = [_Device(f"/dev/ttyUSB{i}", name=f"dev-{i}") for i in range(50)]
    after = set(logging.Logger.manager.loggerDict)

    new_names = after - before
    assert all("dev-" not in name and "ttyUSB" not in name for name in new_names)
    assert len({d._logger.logger for d in devices}) == 1


def test_process_merges_adapter_and_call_extra() -> None:
    """Verify ``SourceLogger.process()`` merges adapter and per-call ``extra``."""
    base_logger = logging.getLogger("faultsmith.tests.extra")
    adapter = SourceLogger(base_logger, SourceLink("Rig(bench)"))

    with LogCapture(logger_name="faultsmith.tests.extra") as logs:
        adapter.info("pulse %d", 1, extra={"trial": 42})

    assert len(logs.records) == 1
    rec = logs.records[0]
    assert [link.label for link in record_link_chain(rec)] == ["Rig(bench)"]
    assert record_source(rec) == "Rig(bench)"
    assert getattr(rec, "trial", None) == 42


def test_find_parent_handles_missing_or_failing_getframe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ``get_logger`` degrades cleanly if ``sys._getframe`` is unavailable."""
    monkeypatch.delattr(sys, "_getframe", raising=False)
    driver = _TtyDriver("/dev/ttyUSB0")
    assert driver._logger.source == "_TtyDriver(/dev/ttyUSB0)"

    def _raise_value_error(_depth: int) -> Any:
        raise ValueError("call stack not deep enough")

    monkeypatch.setattr(sys, "_getframe", _raise_value_error, raising=False)
    driver2 = _TtyDriver("/dev/ttyUSB1")
    assert driver2._logger.source == "_TtyDriver(/dev/ttyUSB1)"


def test_chain_holds_labels_and_objects_in_owner_order() -> None:
    """Verify the chain lists links outermost first, each pointing to its instance."""
    device = _Device("/dev/ttyUSB0", name="left")
    driver = device.driver

    assert [link.label for link in driver._logger.link_chain] == [
        "_Device(left)",
        "_TtyDriver(/dev/ttyUSB0)",
    ]
    assert [link.obj for link in driver._logger.link_chain] == [device, driver]
    assert driver._logger.owner is driver
    assert driver._logger.source == "_Device(left) > _TtyDriver(/dev/ttyUSB0)"


def test_links_are_shared_with_children_and_reachable_via_parent() -> None:
    """Verify a child's ``parent`` is its owner's own link, not a copy."""
    device = _Device("/dev/ttyUSB0", name="left")
    driver_link = device.driver._logger.owner_link

    assert driver_link.parent is device._logger.owner_link
    assert device._logger.owner_link.parent is None
    assert driver_link.parent.parent is None
    assert driver_link.link_chain == (device._logger.owner_link, driver_link)


def test_chain_follows_parent_modes_and_can_parent() -> None:
    """Verify ``parent=None``, explicit parent and ``can_parent`` shape the chain."""
    campaign = _Campaign("sweep-1")
    owner = _Device("/dev/ttyUSB0", name="primary")

    assert [link.obj for link in campaign.device._logger.link_chain] == [
        campaign.device
    ]
    reparented = _TtyDriver("/dev/ttyUSB9", parent=owner._logger)
    assert [link.obj for link in reparented._logger.link_chain] == [owner, reparented]
    detached = _TtyDriver("/dev/ttyUSB9", parent=None)
    assert [link.obj for link in detached._logger.link_chain] == [detached]


def test_hand_made_chain_without_objects() -> None:
    """Verify links without objects are valid and children can extend them."""
    parent = SourceLogger(logging.getLogger("faultsmith.tests.hand"), SourceLink("Rig"))
    child = _TtyDriver("/dev/ttyUSB0", parent=parent)

    assert parent.owner is None
    assert child._logger.source == "Rig > _TtyDriver(/dev/ttyUSB0)"
    assert child._logger.link_chain[0].obj is None


def test_links_do_not_keep_instances_alive() -> None:
    """Verify the chain holds weak references: deleting a device frees it at once."""
    device = _Device("/dev/ttyUSB0", name="left")
    link = device._logger.link_chain[-1]
    child_link = device.driver._logger.link_chain[0]
    assert link.obj is device

    del device

    assert link.obj is None
    assert child_link.obj is None
    assert link.label == "_Device(left)"


def test_owner_without_weakref_support_degrades_to_none() -> None:
    """Verify a ``__slots__`` owner without ``__weakref__`` keeps its label."""

    class _Slotted:
        __slots__ = ("_logger",)

        def __init__(self) -> None:
            self._logger = get_logger(self, parent=None)

    slotted = _Slotted()

    assert slotted._logger.source == "_Slotted"
    assert slotted._logger.owner is None


def test_record_carries_chain_and_pickles_without_objects() -> None:
    """Verify records carry the chain and survive pickling with labels only."""
    device = _Device("/dev/ttyUSB0", name="left")
    with LogCapture(logger_name="faultsmith.drivers.tty") as logs:
        device.driver._logger.info("ping")

    record = logs.records[0]
    assert [link.obj for link in record_link_chain(record)] == [device, device.driver]

    restored = pickle.loads(pickle.dumps(record))
    assert [link.label for link in record_link_chain(restored)] == [
        "_Device(left)",
        "_TtyDriver(/dev/ttyUSB0)",
    ]
    assert [link.obj for link in record_link_chain(restored)] == [None, None]
    assert record_link_chain(restored)[1].parent is record_link_chain(restored)[0]
    assert record_source(restored) == "_Device(left) > _TtyDriver(/dev/ttyUSB0)"


def test_deepcopy_points_links_to_the_copy() -> None:
    """Verify ``deepcopy`` re-targets the chain while ``copy`` keeps the original."""
    device = _Device("/dev/ttyUSB0", name="left")

    clone = copy.deepcopy(device)
    assert clone is not device
    assert clone._logger.owner is clone
    assert clone.driver._logger.link_chain[0].obj is clone
    assert clone.driver._logger.owner_link.parent is clone._logger.owner_link
    assert clone.driver._logger.owner is clone.driver
    assert device._logger.owner is device

    shallow = copy.copy(device)
    assert shallow._logger.owner is device


def test_deepcopy_of_a_child_alone_keeps_the_original_owner_links() -> None:
    """Verify copying only a child leaves its parent link and instances untouched."""
    device = _Device("/dev/ttyUSB0", name="left")

    clone = copy.deepcopy(device.driver)

    assert clone._logger.owner_link.parent is device._logger.owner_link
    assert clone._logger.owner is clone


def test_name_and_label_overrides_by_argument() -> None:
    """Verify ``name=`` replaces the class part and ``label=`` the whole label."""

    class _Shouter:
        def __init__(self, **kwargs: Any) -> None:
            self._logger = get_logger(self, parent=None, **kwargs)

    assert _Shouter(instance_id="left")._logger.source == "_Shouter(left)"
    assert _Shouter(name="CS", instance_id="/dev/x")._logger.source == "CS(/dev/x)"
    assert _Shouter(name="CS")._logger.source == "CS"
    assert _Shouter(label="CS-left", instance_id="a", name="CS")._logger.source == (
        "CS-left"
    )
    assert _Shouter(name="  CS  ")._logger.source == "CS"


def test_name_and_label_overrides_by_class_attribute() -> None:
    """Verify class attributes work, are inherited, and arguments win over them."""

    class _Renamed:
        __log_name__ = "CS"

        def __init__(self, **kwargs: Any) -> None:
            self._logger = get_logger(self, parent=None, **kwargs)

    class _Sub(_Renamed):
        pass

    class _StrayLabel:
        __log_label__ = "FixedLabel"

        def __init__(self, **kwargs: Any) -> None:
            self._logger = get_logger(self, parent=None, **kwargs)

    assert _Renamed(instance_id="left")._logger.source == "CS(left)"
    assert _Sub(instance_id="left")._logger.source == "CS(left)"
    assert _Renamed(instance_id="left", name="X")._logger.source == "X(left)"
    assert _Renamed(instance_id="left", label="Y")._logger.source == "Y"
    # ``__log_label__`` is no longer supported and must not hide the instance_id.
    assert _StrayLabel(instance_id="left")._logger.source == "_StrayLabel(left)"


def test_overridden_label_is_used_in_child_chain_and_links() -> None:
    """Verify a custom label appears in children's sources and in the link."""

    class _Renamed:
        __log_name__ = "CS"

        def __init__(self) -> None:
            self._logger = get_logger(self, instance_id="left")
            self.tty = _TtyDriver("/dev/ttyUSB0")

    device = _Renamed()

    assert device._logger.link_chain[0].label == "CS(left)"
    assert device.tty._logger.source == "CS(left) > _TtyDriver(/dev/ttyUSB0)"


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"name": ""}, ValueError),
        ({"name": "   "}, ValueError),
        ({"label": ""}, ValueError),
        ({"name": "A > B"}, ValueError),
        ({"label": "A > B"}, ValueError),
        ({"name": 5}, TypeError),
        ({"label": b"x"}, TypeError),
    ],
)
def test_invalid_overrides_are_rejected(
    kwargs: dict[str, Any], error: type[Exception]
) -> None:
    """Verify empty, non-string or separator-containing overrides raise at once."""

    class _Shouter:
        pass

    with pytest.raises(error):
        get_logger(_Shouter(), parent=None, **kwargs)


def test_invalid_log_name_attribute_is_rejected() -> None:
    """Verify ``__log_name__`` is validated like the ``name`` argument."""

    class _EmptyName:
        __log_name__ = ""

    class _NonStrName:
        __log_name__ = 3

    with pytest.raises(ValueError, match="__log_name__"):
        get_logger(_EmptyName(), parent=None)
    with pytest.raises(TypeError, match="__log_name__"):
        get_logger(_NonStrName(), parent=None)


def test_set_label_updates_in_place_and_propagates_to_children() -> None:
    """Verify ``SourceLogger.set_label`` mutates the link in place."""

    class _Renamed:
        __log_name__ = "CS"

        def __init__(self) -> None:
            self._logger = get_logger(self, instance_id="/dev/ttyUSB0", parent=None)
            self.tty = _TtyDriver("/dev/ttyUSB0")

    device = _Renamed()
    original_link = device._logger.owner_link
    assert device._logger.source == "CS(/dev/ttyUSB0)"
    assert device.tty._logger.source == "CS(/dev/ttyUSB0) > _TtyDriver(/dev/ttyUSB0)"

    device._logger.set_label(name="Shouter", instance_id="/dev/ttyUSB0")
    assert device._logger.owner_link is original_link
    assert device._logger.source == "Shouter(/dev/ttyUSB0)"
    assert device.tty._logger.source == (
        "Shouter(/dev/ttyUSB0) > _TtyDriver(/dev/ttyUSB0)"
    )

    # Omitted parts are reset: ``name`` falls back to ``__log_name__``.
    device._logger.set_label(instance_id="/dev/ttyUSB1")
    assert device._logger.owner_link is original_link
    assert device._logger.source == "CS(/dev/ttyUSB1)"
    assert device.tty._logger.source == "CS(/dev/ttyUSB1) > _TtyDriver(/dev/ttyUSB0)"

    device._logger.set_label(label="CustomLabel")
    assert device._logger.source == "CustomLabel"
    assert device.tty._logger.source == "CustomLabel > _TtyDriver(/dev/ttyUSB0)"


def test_set_label_without_owner_and_instance_id_validation() -> None:
    """Verify ``set_label`` requires a live owner unless ``label=`` is given."""
    base_logger = logging.getLogger("faultsmith.tests.set_label")
    detached = SourceLogger(base_logger, SourceLink("Rig"))

    with pytest.raises(RuntimeError, match="live owner"):
        detached.set_label(instance_id="left")

    detached.set_label(label="Rig(left)")
    assert detached.source == "Rig(left)"

    class _Plain:
        def __init__(self) -> None:
            self._logger = get_logger(self, parent=None)

    plain = _Plain()
    # The chain separator is discouraged in an instance id, but allowed.
    plain._logger.set_label(instance_id="C > D")
    assert plain._logger.source == "_Plain(C > D)"
    invalid_instance_id: Any = 123
    with pytest.raises(TypeError, match="instance_id"):
        get_logger(_Plain(), instance_id=invalid_instance_id, parent=None)


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_instance_id_counts_as_not_set(blank: str) -> None:
    """Verify an empty or whitespace-only ``instance_id`` is ignored.

    Args:
        blank: Empty or whitespace-only value.
    """

    class _Plain:
        def __init__(self, **kwargs: Any) -> None:
            self._logger = get_logger(self, parent=None, **kwargs)

    assert _Plain(instance_id=blank)._logger.source == "_Plain"

    plain = _Plain(instance_id="i")
    assert plain._logger.source == "_Plain(i)"
    plain._logger.set_label(instance_id=blank)
    assert plain._logger.source == "_Plain"
