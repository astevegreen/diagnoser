"""The denied set for agents' file tools, built from config (PLAN §4.5):

- all of the data root;
- every raw root, including any under G:\\.shortcut-targets-by-id\\;
- the Genome reports folder;
- the app-data folder (the cache and the Edge profile);
- `.local/`;
- any extra folders the owner lists in machine.toml.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from diagnoser.config import Context, MachineConfig


@dataclass(frozen=True)
class Denied:
    label: str  # printed instead of the path: "data root", "raw root r1", ...
    path: Path
    is_local: bool = False  # the repo's .local/


def denied_set(ctx: Context, cfg: MachineConfig | None) -> list[Denied]:
    out: list[Denied] = []
    if cfg is not None:
        if cfg.data_root:
            out.append(Denied("data root", cfg.data_root))
        for token, path in sorted(cfg.raw_roots.items()):
            out.append(Denied(f"raw root {token}", path))
        if cfg.genome_reports:
            out.append(Denied("genome reports", cfg.genome_reports))
        for i, path in enumerate(cfg.extra_denied, 1):
            out.append(Denied(f"denied path {i}", path))
    out.append(Denied("app data", ctx.app_data))
    out.append(Denied(".local", ctx.local, is_local=True))
    return out


def load_for_hook() -> tuple[Context, list[Denied]]:
    """The hooks' view: the real context and config.

    A malformed machine.toml raises, and the hooks then deny every call (fail closed).
    """
    ctx = Context.discover()
    return ctx, denied_set(ctx, ctx.load())
