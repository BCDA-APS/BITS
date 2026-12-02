"""
Make devices from YAML files
=============================

Construct ophyd-style devices from simple specifications in YAML files.

.. autosummary::
    :nosignatures:

    ~make_devices
    ~Instrument
    ~read_device
    ~set_device
"""

import asyncio
import functools
import inspect
import logging
import pathlib
import sys
import time
from typing import Callable

import guarneri
from ophyd_async.core import NotConnected

from apsbits.utils.config_loaders import get_config

logger = logging.getLogger(__name__)

MAIN_NAMESPACE = "__main__"

_instrument = None
oregistry = None


def make_devices(
    *,
    pause: float = 1,
    clear: bool = True,
    file: str,
    path: str | pathlib.Path | None = None,
    device_manager=None,
):
    """
    Initialize ophyd-style devices using a device manager, connect them,
    then make them part of main namespace.

    EXAMPLE::

        make_devices(file="custom_devices.yml")  # devices file on the default path
        make_devices(path="my_configs", file="custom_devices.yml")  # custom path

    PARAMETERS

    pause : float
        Wait 'pause' seconds (default: 1) for slow objects to connect.
    clear : bool
        Clear 'oregistry' first if True (the default).
    file : str
        Path to a YAML/TOML file describing the devices to create (required).
    path : str | pathlib.Path | None
        Directory containing 'file'. If None (default), uses the instrument's
        standard configs path.
    device_manager:
        Device manager used to build the devices. Expects a
        guarneri.Instrument instance (the 'happi' manager is a WIP).
    """
    logger.debug("(Re)Loading local control objects.")
    if file is None:
        logger.error("No custom device file provided.")
        return

    if path is None:
        iconfig = get_config()
        instrument_path_config = iconfig.get("INSTRUMENT_PATH")
        instrument_path = pathlib.Path(instrument_path_config).parent
        configs_path = instrument_path / "configs"
        logger.info(
            f"No custom path provided.\n\nUsing default configs path: {configs_path}"
        )

    else:
        logger.info(f"Using custom path for device files: {path}")
        configs_path = pathlib.Path(path)

    if clear and isinstance(device_manager, guarneri.Instrument):
        main_namespace = sys.modules[MAIN_NAMESPACE]

        # Clear the oregistry and remove any devices registered previously.
        for dev_name in device_manager.devices.device_names:
            # Remove from __main__ namespace any devices registered previously.
            if hasattr(main_namespace, dev_name):
                logger.info("Removing %r from %r", dev_name, MAIN_NAMESPACE)

                delattr(main_namespace, dev_name)

        device_manager.devices.clear()
    elif clear:
        logger.warning(
            "clear=True ignored: device_manager %r is not a guarneri.Instrument.",
            device_manager,
        )

    logger.debug("Loading device files: %r", file)

    # Load each device file
    device_path = configs_path / file
    if not device_path.exists():
        logger.error("Device file not found: %s", device_path)
        return

    else:
        logger.info("Loading device file: %s", device_path)
        if isinstance(device_manager, guarneri.Instrument):
            try:
                asyncio.run(
                    guarneri_namespace_loader(
                        yaml_device_file=device_path,
                        instrument=device_manager,
                        oregistry=device_manager.devices,
                        main=True,
                    )
                )
            except Exception as e:
                logger.error("Error loading device file %s: %s", device_path, str(e))
                logger.error("Full exception:", exc_info=True)
                raise
        elif device_manager == "happi":
            pass
        elif device_manager is None:
            logger.error("No device_manager provided.")
            return
        else:
            logger.error("Unrecognized device_manager: %r", device_manager)
            raise ValueError(f"Unrecognized device_manager: {device_manager!r}")
    if pause > 0:
        logger.debug(
            "Waiting %s seconds for slow objects to connect.",
            pause,
        )
        time.sleep(pause)


async def guarneri_namespace_loader(
    yaml_device_file, instrument=None, oregistry=None, main=True
):
    """
    Load our ophyd-style controls as described in a YAML file into the main namespace.

    PARAMETERS

    yaml_device_file : str or pathlib.Path
        YAML file describing ophyd-style controls to be created.
    main : bool
        If ``True`` add these devices to the ``__main__`` namespace.

    """
    logger.debug("Devices file %r.", str(yaml_device_file))
    t0 = time.time()

    current_devices = oregistry.device_names
    instrument.load(yaml_device_file)

    try:
        await instrument.connect()
    except NotConnected as exc:
        logger.exception(exc)

    logger.info("Devices loaded in %.3f s.", time.time() - t0)
    if main:
        main_namespace = sys.modules[MAIN_NAMESPACE]
        for label in sorted(oregistry.device_names):
            if label in current_devices:
                continue
            logger.info("Adding ophyd device %r to main namespace", label)
            setattr(main_namespace, label, oregistry[label])


def init_instrument(device_manager):
    """Set the global instrument instance"""
    if device_manager == "guarneri":
        global _instrument
        global oregistry
        _instrument = guarneri.Instrument({})
        oregistry = _instrument.devices
        # Like make_devices does for devices, put the device I/O functions in
        # __main__ so the queueserver's function_execute can call them.
        main_namespace = sys.modules[MAIN_NAMESPACE]
        for func in (read_device, set_device):
            setattr(main_namespace, func.__name__, func)
        return _instrument, oregistry
    elif device_manager == "happi":
        logger.info("Happi device manager not implemented yet.")
        return None, None
    elif device_manager is None:
        logger.error(
            "No device_manager provided.\n Please state if you want to use "
            "guarneri or happi"
        )
        return None, None
    else:
        logger.error(
            "Unknown device_manager %r. Use 'guarneri' or 'happi'.", device_manager
        )
        return None, None


def with_registry(func: Callable) -> Callable:
    """
    Decorator that provides access to the instrument's device registry.
    Injects 'oregistry' as the first argument to the decorated function.

    A decorated generator function (a bluesky plan) stays a generator function
    and its signature omits 'oregistry', so the bluesky queueserver recognizes
    it as a plan and validates only the caller-supplied arguments.
    """

    def resolve(oregistry):
        if oregistry is None:
            if _instrument is None:
                raise RuntimeError(
                    'Instrument not set. Call init_instrument("guarneri") first.'
                )
            else:
                oregistry = _instrument.devices
        return oregistry

    if inspect.isgeneratorfunction(func):

        @functools.wraps(func)
        def wrapper(*args, oregistry=None, **kwargs):
            return (yield from func(resolve(oregistry), *args, **kwargs))

    else:

        @functools.wraps(func)
        def wrapper(*args, oregistry=None, **kwargs):
            return func(resolve(oregistry), *args, **kwargs)

    signature = inspect.signature(func)
    wrapper.__signature__ = signature.replace(
        parameters=list(signature.parameters.values())[1:]
    )
    return wrapper


@with_registry
def read_device(oregistry, name):
    """
    Read every signal of device ``name``.

    Returns ``{signal: {"value": ..., "timestamp": ...}}``. Exposed to the bluesky
    queueserver's ``function_execute`` (used by MCP servers such as bait_mcp); the
    caller's user group must list it in ``allowed_functions``.
    """
    return {signal: dict(reading) for signal, reading in oregistry[name].read().items()}


@with_registry
def set_device(oregistry, name, value):
    """
    Set device ``name`` to ``value`` and wait until it finishes.

    Returns ``{"device": name, "value": value}``. Exposed to the queueserver like
    :func:`read_device`.
    """
    status = oregistry[name].set(value)
    status.wait()
    return {"device": name, "value": value}
