"""Tests for init_instrument and make_devices in apsbits.core.instrument_init."""

import inspect
import logging
import pathlib
import sys

import guarneri
import pytest
from bluesky_queueserver.manager.profile_ops import check_if_function_allowed
from bluesky_queueserver.manager.profile_ops import (
    existing_plans_and_devices_from_nspace,
)
from bluesky_queueserver.manager.profile_ops import load_user_group_permissions
from bluesky_queueserver.manager.profile_ops import validate_plan
from ophyd.sim import SynAxis

from apsbits.core import instrument_init
from apsbits.core.instrument_init import init_instrument
from apsbits.core.instrument_init import make_devices
from apsbits.demo_instrument.plans import sim_plans


def test_init_instrument_guarneri():
    """'guarneri' returns an Instrument and its device registry."""
    inst, oreg = init_instrument("guarneri")
    assert isinstance(inst, guarneri.Instrument)
    assert oreg is inst.devices


def test_init_instrument_none():
    """None is handled explicitly and returns (None, None)."""
    assert init_instrument(None) == (None, None)


def test_init_instrument_unknown():
    """An unknown manager string returns (None, None), not an implicit None."""
    assert init_instrument("bogus") == (None, None)


def test_init_instrument_happi():
    """The not-yet-implemented 'happi' manager returns (None, None)."""
    assert init_instrument("happi") == (None, None)


def test_make_devices_missing_file_returns(tmp_path):
    """A missing device file logs an error and returns without loading."""
    inst = guarneri.Instrument({})
    result = make_devices(
        file="does_not_exist.yml",
        path=str(tmp_path),
        device_manager=inst,
        clear=False,
        pause=0,
    )
    assert result is None


def test_make_devices_reraises_on_load_error(monkeypatch, tmp_path):
    """A failure while loading the device file propagates (no silent swallow)."""
    inst = guarneri.Instrument({})
    (tmp_path / "devices.yml").write_text("[]\n")

    async def _boom(*args, **kwargs):
        raise RuntimeError("load failed")

    monkeypatch.setattr(instrument_init, "guarneri_namespace_loader", _boom)
    with pytest.raises(RuntimeError, match="load failed"):
        make_devices(
            file="devices.yml",
            path=str(tmp_path),
            device_manager=inst,
            clear=False,
            pause=0,
        )


def test_make_devices_rejects_string_manager(tmp_path):
    """Passing the string 'guarneri' (not an Instrument instance) is rejected."""
    (tmp_path / "devices.yml").write_text("[]\n")
    with pytest.raises(ValueError, match="Unrecognized device_manager"):
        make_devices(
            file="devices.yml",
            path=str(tmp_path),
            device_manager="guarneri",
            clear=False,
            pause=0,
        )


def test_make_devices_warns_when_clear_ignored(tmp_path, caplog):
    """clear=True with a non-Instrument manager logs a warning."""
    (tmp_path / "devices.yml").write_text("[]\n")
    with caplog.at_level(logging.WARNING):
        make_devices(
            file="devices.yml",
            path=str(tmp_path),
            device_manager="happi",
            clear=True,
            pause=0,
        )
    assert "clear=True ignored" in caplog.text


def test_with_registry_plans_visible_to_queueserver():
    """@with_registry plans are listed by the queueserver and hide 'oregistry'."""
    names = ["sim_count_plan", "sim_print_plan", "sim_rel_scan_plan"]
    nspace = {name: getattr(sim_plans, name) for name in names}

    existing_plans, *_ = existing_plans_and_devices_from_nspace(nspace=nspace)

    assert sorted(existing_plans) == names
    for name in names:
        params = [p["name"] for p in existing_plans[name]["parameters"]]
        assert "oregistry" not in params
    ok, msg = validate_plan(
        {"name": "sim_count_plan", "kwargs": {"num": 2}},
        allowed_plans=existing_plans,
        allowed_devices={},
    )
    assert ok, msg


def test_init_instrument_exposes_device_io_to_queueserver():
    """init_instrument puts read_device/set_device in __main__ for function_execute."""
    init_instrument("guarneri")
    main_namespace = sys.modules[instrument_init.MAIN_NAMESPACE]
    assert main_namespace.read_device is instrument_init.read_device
    assert main_namespace.set_device is instrument_init.set_device


def test_device_io_uses_the_instrument_registry():
    """read_device/set_device look devices up by name and hide 'oregistry'."""
    _, oreg = init_instrument("guarneri")
    oreg.register(SynAxis(name="io_motor"))

    assert list(inspect.signature(instrument_init.read_device).parameters) == ["name"]
    assert list(inspect.signature(instrument_init.set_device).parameters) == [
        "name",
        "value",
    ]
    assert instrument_init.set_device("io_motor", 2.5) == {
        "device": "io_motor",
        "value": 2.5,
    }
    assert instrument_init.read_device("io_motor")["io_motor"]["value"] == 2.5


def test_template_permits_device_io_for_primary():
    """The instrument template lets group 'primary' call the device I/O functions."""
    path = (
        pathlib.Path(instrument_init.__file__).parents[1]
        / "demo_instrument"
        / "qserver"
        / "user_group_permissions.yaml"
    )
    permissions = load_user_group_permissions(path)
    for name in ("read_device", "set_device"):
        assert check_if_function_allowed(
            name, group_name="primary", user_group_permissions=permissions
        )
