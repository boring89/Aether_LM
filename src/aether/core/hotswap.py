"""Hot swap of one component (M43 S4, docs/m43.md §6.2): new code for Mind, Spine, IO or VE without a restart.

- A component that can be swapped mixes in ``HotSwappable``. It remembers the arguments it was built with and must
  keep its state on disk (it saves in ``on_stop`` and loads in ``on_initialize``).
- ``reload_package`` re-runs the package's modules: those imported last (the ones the others depend on) first, the
  package itself last.
- ``respawn`` builds a new instance from the reloaded class, with the same arguments.
- ``swap`` puts it on the bus in place of the old one, after a handshake. The new component must declare exactly
  the capabilities and data types the old one did, with the same shapes. If not, it is refused, the old one goes
  back, and the update waits for a restart at her sleep (S2).

Core, LM and Guard never mix it in, so they are never swapped (the manifest says the same).
"""

from __future__ import annotations

import functools
import importlib
import sys

from .component.dmz import DMZ


class SwapRefused(RuntimeError):
    pass


class HotSwappable:
    hot_swappable = True

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        init = cls.__dict__.get("__init__")
        if init is None or getattr(init, "_remembers", False):
            return

        @functools.wraps(init)
        def remembering(self, *args, **kw):
            if "_spawn_args" not in self.__dict__:  # the outermost __init__ sees what the caller gave
                self.__dict__["_spawn_args"] = (args, kw)
            init(self, *args, **kw)

        remembering._remembers = True
        cls.__init__ = remembering


def swappable(component) -> bool:
    return bool(getattr(component, "hot_swappable", False)) and "_spawn_args" in component.__dict__


def package_of(module_name: str) -> str:
    return ".".join(module_name.split(".")[:2])


def reload_package(package: str) -> list[str]:
    # sys.modules keeps a module at the place where its import *finished*, so a module comes after what it
    # imports: reloading in that order lets each one bind its dependencies' new code. (12-17: the reversed order
    # reloaded spine.component before spine.planner, and the new component kept calling the old plan().)
    names = [n for n in list(sys.modules) if (n == package or n.startswith(package + ".")) and sys.modules[n]]
    subs = [n for n in names if n != package]
    order = subs + ([package] if package in names else [])
    for name in order:
        importlib.reload(sys.modules[name])
    return order


def respawn(component):
    """A new instance of the component's (reloaded) class, built with the same arguments."""
    if not swappable(component):
        raise SwapRefused(f"{component.name} cannot be swapped live")
    cls = type(component)
    module = sys.modules[cls.__module__]
    new_cls = getattr(module, cls.__qualname__)
    args, kwargs = component.__dict__["_spawn_args"]
    return new_cls(*args, **kwargs)


def shape(component) -> dict:
    """What others may rely on: capability and data type names, with their parameters, risk and schema."""
    dmz = DMZ(component.name)
    component.define(dmz)
    return {"capabilities": {k: (repr(c.params), repr(c.risk)) for k, c in dmz.capabilities.items()},
            "types": {k: repr(t) for k, t in dmz.types.items()}}


def swap(core, old, new) -> None:
    """Put ``new`` on the bus in place of ``old`` (same name). Raises SwapRefused, leaving ``old`` running."""
    if new.name != old.name:
        raise SwapRefused(f"{new.name} is not {old.name}")
    before, after = shape(old), shape(new)
    if before != after:
        changed = sorted(k for part in ("capabilities", "types")
                         for k in set(before[part]) | set(after[part]) if before[part].get(k) != after[part].get(k))
        raise SwapRefused(f"{old.name} changed what others use: {', '.join(changed)[:200]}")
    core.unregister(old.name)  # stops it; it saves its state
    try:
        core.register(new)  # starts it when the core runs; it loads its state
    except Exception as exc:
        core.register(old)
        raise SwapRefused(f"{new.name} could not take its place: {exc}") from exc
