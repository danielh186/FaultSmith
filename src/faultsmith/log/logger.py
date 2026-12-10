# Copyright (c) 2026 Daniel Hahn, All Rights Reserved

"""Per-instance source labels for log records, with automatic ownership chains.

**The problem.** Stdlib loggers are named after modules: every ChipSHOUTER logs
through ``logging.getLogger("faultsmith.devices.chipshouter")``. With two
devices connected, their log lines cannot be told apart. Creating one stdlib
logger per instance (``"...chipshouter.left"``) is not an option, because the
stdlib keeps every logger forever in ``logging.Logger.manager.loggerDict``.

**The solution.** :func:`get_logger` returns a :class:`SourceLogger`, a small
:class:`logging.LoggerAdapter` around the shared module logger. It works like a
normal logger (``.debug()``, ``.info()``, …) and adds the attribute
``logger_owner_link`` to every record it logs. That :class:`SourceLink` belongs to
the logging instance, and its ``parent`` links lead up to the outermost owner, one
link per component (:attr:`SourceLink.link_chain` lists them outermost first). The
labels of these links, joined with ``" > "``, form the *source label* of the
instance (:attr:`SourceLogger.source`, :func:`record_source`):

.. code-block:: text

   TtyDriver(/dev/ttyUSB0)                         # class name + instance id
   ChipSHOUTER(left)                               # custom label (label=)
   ChipSHOUTER(left) > TtyDriver(/dev/ttyUSB0)     # owner > component

The adapter is garbage-collected with its instance. The formatters in
:mod:`faultsmith.log.formatters` write the source label into every output: as the
aligned source column on the console, as ``[source]`` in text files, and as the
``source`` field in JSON Lines. The same label can be used to filter records with
:class:`~faultsmith.log.SourceFilter` (for example, to write one device's records
to its own file) and to assert on them in unit tests with
:class:`~faultsmith.log.LogCapture` (``source=`` or ``source_contains=``).

**Ownership chains.** A *component* is any class that gets its logger from
:func:`get_logger`, such as a device, a driver or a campaign runner. When a
component (the owner) creates another component (the child) in its ``__init__``,
the child's label is prefixed with the owner's label. With the default
``parent="auto"``, the child's :func:`get_logger` call walks the call stack,
looking for the nearest calling object (``self``) whose ``_logger`` is a
:class:`SourceLogger`.

* **Owners must create their logger first.** Make ``get_logger`` one of the
  first statements of ``__init__``, and in any case call it before constructing
  child components. A child created earlier finds no ``self._logger`` on its
  owner and is labelled without the owner prefix. This also ensures that
  anything ``__init__`` logs already carries the label.
* **An owner can refuse to be a prefix.** Top-level orchestrators such as
  campaign runners pass ``can_parent=False`` to their own ``get_logger`` call to
  be excluded from the source string and stop the stack walk, so the devices
  they create get no outer prefix such as ``Campaign(...) > ...``.
* **A child can choose its parent.** ``parent=None`` gives it no prefix (e.g. a
  bus shared by several devices); ``parent=some_source_logger`` sets the owner
  explicitly, skipping the stack walk.

**Owner objects.** Each :class:`SourceLink` also refers to the component instance
it was created for (:attr:`SourceLink.obj`), so a custom formatter can read
parameters of the objects behind a record, for example
``record_link_chain(record)[-1].obj.port``. The reference is *weak*, so a logger never
keeps its device alive. Formatters must therefore expect:

* ``obj`` is ``None`` when the instance has been garbage-collected, or when its
  class cannot be weakly referenced (``__slots__`` without ``"__weakref__"``).
* The instance can be partially initialised: ``get_logger`` is one of the first
  statements of ``__init__``, so use ``getattr(obj, "port", None)``.
* A formatter may run in another thread (``QueueListener``). Read plain attributes
  only; never call methods that do I/O or log, they can deadlock or recurse.
* Pickling a record (``multiprocessing`` queues, ``SocketHandler``) keeps the
  labels and drops the objects. ``copy.deepcopy`` of a component points its links
  to the copy, while ``copy.copy`` keeps pointing to the original.

Usage:

.. code-block:: python

   class TtyDriver:
       def __init__(self, port: str) -> None:
           self._logger = get_logger(self, instance_id=port)


   class ChipSHOUTER:
       def __init__(self, port: str, *, name: str | None = None) -> None:
           label = f"ChipSHOUTER({name})" if name else None
           self._logger = get_logger(self, instance_id=port, label=label)
           self.tty = TtyDriver(port)

       def arm(self) -> None:
           self._logger.info(fmt.State("idle", "armed"))


   left = ChipSHOUTER("/dev/ttyUSB0", name="left")
   left._logger.source      # "ChipSHOUTER(left)" (label wins over instance_id)
   left.tty._logger.source  # "ChipSHOUTER(left) > TtyDriver(/dev/ttyUSB0)"
   left.arm()               # logs "state: idle → armed" from ChipSHOUTER(left)

Always bind the logger to ``self._logger``. The stack walk looks for that name,
and Ruff's logging rules only inspect calls on it.
"""

from __future__ import annotations

import copy
import logging
import sys
import weakref
from collections.abc import MutableMapping, Sequence
from typing import Any, Literal, override

#: Separator between the labels of a source chain (``parent > child``).
SOURCE_SEPARATOR: str = " > "

#: Record attribute carrying the :class:`SourceLink` of a :class:`SourceLogger`.
_LINK_ATTR: str = "logger_owner_link"


class SourceLink:
    """Node of the ownership list: the label of one component and its owner's node.

    Each component has one link. :attr:`parent` is the link of the component that
    created it, or ``None`` for the outermost one. :attr:`link_chain` follows
    ``parent`` to list the whole path.

    A link refers to its instance only weakly (:attr:`obj`) and to its parent only
    as a link, so it never keeps a hardware object alive.

    Links compare and hash by identity. Pickling keeps labels and parents and drops
    the instances. ``copy.deepcopy`` points a link to the copy of its instance when
    both are copied in the same call.
    """

    __slots__ = ("_ref", "label", "parent")

    #: Label of this component only, e.g. ``"TtyDriver(/dev/ttyUSB0)"``.
    label: str

    #: Link of the owner that created this component, or ``None`` for the outermost.
    #: e.g. ``tty._logger.owner_link.parent`` is
    #: ``chipshouter._logger.owner_link``.
    parent: SourceLink | None

    #: Weak reference to the component instance, or ``None`` if not available.
    _ref: weakref.ReferenceType[Any] | None

    def __init__(
        self,
        label: str,
        obj: object | None = None,
        parent: SourceLink | None = None,
    ) -> None:
        """Initialize the link.

        Args:
            label: Label of this component only (without its owners).
            obj: Component instance this label belongs to. It is only weakly
                referenced; an instance that cannot be weakly referenced is
                treated like ``None``. Defaults to ``None``.
            parent: Link of the owning component, or ``None`` if this component
                has no owner. Defaults to ``None``.
        """
        self.label = label
        self.parent = parent
        self._ref = None
        if obj is not None:
            try:
                self._ref = weakref.ref(obj)
            except TypeError:
                self._ref = None

    @property
    def obj(self) -> Any:
        """Component instance, or ``None`` if it is gone or was not available."""
        return None if self._ref is None else self._ref()

    @property
    def link_chain(self) -> tuple[SourceLink, ...]:
        """Links of the parent owners and of this component's own owner.

        The tuple starts with the outermost parent owner, followed by the parent
        owners down to the one that created this component, and ends with this
        link itself (the own owner), so it is never empty. Each call walks
        :attr:`parent` upward; nothing is stored.
        """
        links: list[SourceLink] = []
        link: SourceLink | None = self
        while link is not None:
            links.append(link)
            link = link.parent
        return tuple(reversed(links))

    @override
    def __repr__(self) -> str:
        return f"SourceLink({self.label!r})"

    def __reduce__(
        self,
    ) -> tuple[type[SourceLink], tuple[str, None, SourceLink | None]]:
        """Pickle labels and parents only, because weak references cannot be pickled.

        Returns:
            Callable and arguments that rebuild the link without its instance.
        """
        return (SourceLink, (self.label, None, self.parent))

    def __deepcopy__(self, memo: dict[int, Any]) -> SourceLink:
        """Point the copy to copied instances and parents of the same copy call.

        Args:
            memo: The ``copy.deepcopy`` memo of the running copy operation.

        Returns:
            A link to the copies of the instance and the parent, or this link if
            neither is part of the copy operation.
        """
        obj = self.obj
        copied_obj = memo.get(id(obj)) if obj is not None else None
        parent = copy.deepcopy(self.parent, memo) if self.parent is not None else None
        if copied_obj is None and parent is self.parent:
            return self
        return SourceLink(self.label, obj if copied_obj is None else copied_obj, parent)


def link_chain_label(link_chain: Sequence[SourceLink]) -> str:
    """Join the labels of ``link_chain`` into the source label.

    Args:
        link_chain: Links of the parent owners and the own owner, outermost first.

    Returns:
        Labels joined by ``" > "``, e.g. ``"ChipSHOUTER(left) > TtyDriver(/dev/x)"``.
    """
    return SOURCE_SEPARATOR.join(link.label for link in link_chain)


def record_owner_link(record: logging.LogRecord) -> SourceLink | None:
    """Return the link of the component that emitted ``record``.

    Args:
        record: Stdlib log record.

    Returns:
        The :class:`SourceLink` that a :class:`SourceLogger` put on ``record``
        (its :attr:`~SourceLink.parent` links lead to the parent owners), or
        ``None`` for records that were not logged through a :class:`SourceLogger`.
    """
    link = getattr(record, _LINK_ATTR, None)
    return link if isinstance(link, SourceLink) else None


def record_link_chain(record: logging.LogRecord) -> tuple[SourceLink, ...]:
    """Return the link chain of the component that emitted ``record``.

    Args:
        record: Stdlib log record.

    Returns:
        The links of the parent owners and the own owner, outermost first (see
        :attr:`SourceLink.link_chain`), or an empty tuple for records that were
        not logged through a :class:`SourceLogger`.
    """
    owner_link = record_owner_link(record)
    return owner_link.link_chain if owner_link is not None else ()


def record_source(record: logging.LogRecord) -> str:
    """Return the FaultSmith source label of a log ``record``.

    Args:
        record: Stdlib log record.

    Returns:
        The joined labels of :func:`record_link_chain` when present, else a
        ``record.logger_source`` attribute set by hand (``extra=``), else the
        logger name ``record.name``.
    """
    owner_link = record_owner_link(record)
    if owner_link is not None:
        return link_chain_label(owner_link.link_chain)
    return getattr(record, "logger_source", record.name)


class SourceLogger(logging.LoggerAdapter[logging.Logger]):
    """Per-instance logger adapter attaching its :class:`SourceLink` to records."""

    #: Link of this logger's own owner (the instance). Its parents are the parent
    #: owners above it, see :attr:`SourceLink.link_chain`.
    owner_link: SourceLink

    #: Whether ``parent="auto"`` may pick this logger as a parent (explicit ``parent=``
    #: ignores it).
    can_parent: bool

    def __init__(
        self,
        logger: logging.Logger,
        owner_link: SourceLink,
        *,
        can_parent: bool = True,
    ) -> None:
        """Initialize the source logger adapter.

        Args:
            logger: Underlying stdlib logger (typically the component module logger).
            owner_link: Link of this instance's own owner. Its parent links name
                the parent owners. It is attached to every record as
                ``extra["logger_owner_link"]``.
            can_parent: Whether ``parent="auto"`` may pick this logger as the parent
                of components created later. An explicit ``parent=`` ignores it.
                Defaults to ``True``.
        """
        super().__init__(logger, {_LINK_ATTR: owner_link})
        self.owner_link = owner_link
        self.can_parent = can_parent

    @property
    def link_chain(self) -> tuple[SourceLink, ...]:
        """Links of the parent owners and of this logger's own owner.

        The tuple starts with the outermost parent owner and ends with the link
        of this logger's own owner (:attr:`owner`). See
        :attr:`SourceLink.link_chain`.
        """
        return self.owner_link.link_chain

    @property
    def source(self) -> str:
        """Human-readable ownership path, derived from :attr:`link_chain`."""
        return link_chain_label(self.link_chain)

    @property
    def owner(self) -> Any:
        """Instance this logger belongs to, or ``None`` if it is gone."""
        return self.owner_link.obj

    def set_label(
        self,
        *,
        instance_id: str | None = None,
        name: str | None = None,
        label: str | None = None,
    ) -> None:
        """Update this logger's :attr:`SourceLink.label` in place.

        The label is rebuilt from the given arguments as :func:`get_logger`
        would build it, so this is no partial update: every part that is not
        passed is reset. For example, ``set_label(instance_id="/dev/ttyUSB1")``
        replaces an earlier ``label=`` argument, and an earlier ``name=``
        argument by the class name (or ``__log_name__``). Pass all parts that
        should be kept.

        Mutating :attr:`SourceLink.label` in place preserves the link's
        identity, parent reference, and any child components' ownership chains.
        Already-emitted records whose source is resolved lazily (such as
        records buffered in :class:`~faultsmith.log.LogCapture`) will also
        reflect the updated label when read afterwards.

        Args:
            instance_id: Instance identifier (e.g., ``"/dev/ttyUSB0"``). Empty or
                whitespace-only values count as not set. Defaults to ``None``.
            name: Optional replacement for the class-name part of the label.
                Defaults to ``None``.
            label: Optional replacement for the whole label, ignoring
                ``instance_id`` and ``name``. Defaults to ``None``.

        Raises:
            RuntimeError: If ``label`` is ``None`` and :attr:`owner` is no
                longer available to resolve the class label from.
            TypeError: If any provided label component is not a ``str``.
            ValueError: If ``name`` or ``label`` is empty or whitespace-only,
                or contains :data:`~faultsmith.log.logger.SOURCE_SEPARATOR`.
        """
        if label is not None:
            self.owner_link.label = _checked_label(label, "label")
            return
        owner = self.owner
        if owner is None:
            raise RuntimeError(
                "Cannot resolve label without a live owner instance; "
                "pass label= explicitly."
            )
        self.owner_link.label = _resolve_label(
            owner, instance_id=instance_id, name=name, label=None
        )

    @override
    def process(
        self,
        msg: Any,
        kwargs: MutableMapping[str, Any],
    ) -> tuple[Any, MutableMapping[str, Any]]:
        """Merge adapter ``extra`` with per-call ``extra`` for Python 3.12+ safety.

        Args:
            msg: Log message object or format string.
            kwargs: Logging keyword arguments for the call.

        Returns:
            Tuple of ``(msg, kwargs)`` with merged ``extra`` dictionary.
        """
        extra: dict[str, Any] = dict(self.extra) if self.extra else {}
        call_extra = kwargs.get("extra")
        if call_extra:
            extra.update(call_extra)
        kwargs["extra"] = extra
        return msg, kwargs


def _find_parent_logger(owner: object) -> SourceLogger | None:
    """Walk caller frames once at init time to locate ``owner``'s creator logger.

    Stops at the nearest calling object whose ``_logger`` is a
    :class:`SourceLogger`. If that logger has ``can_parent=False``, the walk
    stops and returns ``None`` rather than continuing to outer callers.

    Args:
        owner: Component instance requesting a logger.

    Returns:
        The nearest enclosing caller's :class:`SourceLogger` if it has
        ``can_parent=True``, or ``None`` if it has ``can_parent=False`` or no
        enclosing :class:`SourceLogger` exists.
    """
    getframe = getattr(sys, "_getframe", None)
    if getframe is None:
        return None

    try:
        frame = getframe(2)
    except ValueError:
        return None

    try:
        while frame is not None:
            caller = frame.f_locals.get("self")
            if caller is not None and caller is not owner:
                candidate = getattr(caller, "_logger", None)
                if isinstance(candidate, SourceLogger):
                    return candidate if candidate.can_parent else None
            frame = frame.f_back
        return None
    finally:
        del frame


def _checked_label(value: object, what: str) -> str:
    """Validate a user-supplied label part.

    Args:
        value: The value to check.
        what: Name of the setting, used in error messages.

    Returns:
        ``value`` without surrounding whitespace.

    Raises:
        TypeError: If ``value`` is not a ``str``.
        ValueError: If ``value`` is empty or contains the chain separator
            ``" > "``.
    """
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a str, got {type(value).__name__}")
    text = value.strip()
    if not text:
        raise ValueError(f"{what} must not be empty")
    if SOURCE_SEPARATOR in text:
        raise ValueError(f"{what} must not contain {SOURCE_SEPARATOR!r}: {text!r}")
    return text


def _optional_label(value: object, what: str) -> str | None:
    """Validate an optional label part, treating blank values as not set.

    Unlike :func:`_checked_label`, the chain separator ``" > "`` is allowed.
    It is bad practice in an instance id, because the console formatter
    shortens long sources at that separator, but not an error.

    Args:
        value: The value to check: ``None``, a ``str``, or anything else.
        what: Name of the setting, used in error messages.

    Returns:
        ``None`` if ``value`` is ``None``, empty or whitespace-only, otherwise
        ``value`` without surrounding whitespace.

    Raises:
        TypeError: If ``value`` is neither ``None`` nor a ``str``.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{what} must be a str, got {type(value).__name__}")
    return value.strip() or None


def _resolve_label(
    owner: object,
    *,
    instance_id: str | None,
    name: str | None,
    label: str | None,
) -> str:
    """Build the label of one component from arguments and class attributes.

    Args:
        owner: Component instance requesting a logger.
        instance_id: Optional technical identifier.
        name: Optional replacement for the class-name part (argument).
        label: Optional replacement for the whole label (argument).

    Returns:
        The label: ``label``, else ``<name>(<instance_id>)`` or just ``<name>``,
        where ``<name>`` is ``name``, else ``__log_name__``, else the class
        name.
    """
    if label is not None:
        return _checked_label(label, "label")

    cls = type(owner)
    if name is None:
        name = getattr(cls, "__log_name__", None)
        what = "__log_name__"
    else:
        what = "name"
    component = cls.__name__ if name is None else _checked_label(name, what)
    tag = _optional_label(instance_id, "instance_id")
    return f"{component}({tag})" if tag else component


def get_logger(
    owner: object,
    *,
    instance_id: str | None = None,
    name: str | None = None,
    label: str | None = None,
    logger_name: str | None = None,
    parent: SourceLogger | None | Literal["auto"] = "auto",
    can_parent: bool = True,
) -> SourceLogger:
    """Create a :class:`SourceLogger` for ``owner``, auto-linking to its parent.

    Wraps the component's module logger rather than creating per-instance stdlib
    loggers so transient hardware instances never leak entries in
    ``logging.Logger.manager.loggerDict``.

    Store the returned adapter on ``self._logger`` (never ``self._log``) so Ruff's
    logging rules inspect every call site. Call it as one of the first statements
    of ``__init__``, before constructing any child component. Children look up
    ``self._logger`` on their creator to build their ownership chain.

    Args:
        owner: Component instance owning this logger (usually ``self``).
        instance_id: Instance identifier (e.g., ``"/dev/ttyUSB0"``). Without it,
            the label is the bare class name. Empty or whitespace-only values
            count as not set. Defaults to ``None``.
        name: Replaces the class-name part of the label (``name="CS"`` gives
            ``CS(/dev/ttyUSB0)``). Wins over the class attribute
            ``__log_name__``. Defaults to ``None``.
        label: Replaces the whole label, ignoring ``instance_id`` and ``name``
            (e.g., ``label="ChipSHOUTER(left)"`` for a human-friendly name).
            Defaults to ``None``.
        logger_name: Explicit stdlib logger name override. Keeping this at default is
            strongly encouraged to keep the logger hierarchy (``faultsmith.*``) intact!
            Defaults to ``type(owner).__module__`` when ``None``.
        parent: ``"auto"`` to discover the creating owner via stack inspection, an
            explicit :class:`SourceLogger`, or ``None`` to opt out of parenting.
            Defaults to ``"auto"``.
        can_parent: Whether ``parent="auto"`` may pick this logger as the parent of
            components created later. Set to ``False`` on top-level runners such as
            campaigns; ``False`` also stops the stack walk so outer callers do not
            become the parent either. An explicit ``parent=`` ignores it. Defaults
            to ``True``.

    Returns:
        Configured :class:`SourceLogger` wrapping the component's module logger.

    Raises:
        TypeError: If ``instance_id``, ``name``, ``label`` or ``__log_name__``
            is not a ``str``.
        ValueError: If ``name``, ``label`` or ``__log_name__`` is empty or
            whitespace-only, or contains
            :data:`~faultsmith.log.logger.SOURCE_SEPARATOR`.
    """
    segment = _resolve_label(owner, instance_id=instance_id, name=name, label=label)

    resolved_parent = _find_parent_logger(owner) if parent == "auto" else parent
    owner_link = SourceLink(
        segment, owner, resolved_parent.owner_link if resolved_parent else None
    )

    return SourceLogger(
        logging.getLogger(logger_name or type(owner).__module__),
        owner_link,
        can_parent=can_parent,
    )
