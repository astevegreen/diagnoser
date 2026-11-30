"""The settings gate and the encryption check (PLAN §4.5).

- Settings gate: before any agent reads health data on a machine, the owner
  confirms on the page that Claude's model-training setting and Antigravity's
  Enable Telemetry are off. Until then the agent read commands refuse. There
  is no CLI form of the confirmation.
- Encryption check: on a machine marked `portable`, every command that reads
  real data refuses while BitLocker reports off. On the desktop it only warns
  (the owner's accepted risk). It is a nudge, not a boundary.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from diagnoser import winsys
from diagnoser.config import Context, MachineConfig
from diagnoser.errors import GateRefused

# System.Volume.BitLockerProtection. Only 2 ("off") has been seen on a real
# machine (the desktop, 29 Nov 2026); the rest is to confirm on the laptop,
# including how Device Encryption reports (PLAN §9).
STATE_LABELS = {
    0: "not encryptable",
    1: "on",
    2: "off",
    3: "encrypting",
    4: "decrypting",
    5: "suspended",
    6: "on (locked)",
    7: "unknown state 7",
    8: "waiting for activation",
}
ON_VALUES = frozenset({1, 6})

# Tests replace this with a fake; nothing else does.
reader = winsys.bitlocker_protection


@dataclass
class Volume:
    drive: str
    roles: list[str]
    value: int | None

    @property
    def on(self) -> bool:
        return self.value in ON_VALUES

    @property
    def state(self) -> str:
        if self.value is None:
            return "not reported"
        return STATE_LABELS.get(self.value, f"unknown state {self.value}")

    @property
    def counts(self) -> bool:
        """Whether this volume's state decides the check.

        The system volume always counts (transcripts, the cache and Drive's own
        cache live there). Another volume counts when it reports a state; a
        virtual drive such as Drive's G: usually reports nothing.
        """
        return "system" in self.roles or self.value is not None


@dataclass
class EncryptionStatus:
    portable: bool
    volumes: list[Volume] = field(default_factory=list)

    @property
    def problems(self) -> list[Volume]:
        return [v for v in self.volumes if v.counts and not v.on]

    @property
    def ok(self) -> bool:
        return not self.problems

    def describe(self) -> str:
        return "; ".join(f"{v.drive} {v.state}" + (f" ({v.value})" if v.value is not None else "") for v in self.volumes)


def _drive(path) -> str | None:
    d = os.path.splitdrive(str(path))[0]
    return d.upper() if len(d) == 2 and d[1] == ":" else None


def encryption_status(ctx: Context, cfg: MachineConfig) -> EncryptionStatus:
    roles: dict[str, list[str]] = {}

    def add(path, role):
        d = _drive(path)
        if d:
            roles.setdefault(d, []).append(role)

    add(os.environ.get("SystemDrive", "C:") + "\\", "system")
    add(ctx.app_data, "app data")
    add(ctx.repo, "repo")
    if cfg.data_root:
        add(cfg.data_root, "data root")
    # Real-data commands read these too (inventory, backup, and extract later), so their volumes count.
    for token, path in sorted(cfg.raw_roots.items()):
        add(path, f"raw root {token}")
    if cfg.genome_reports:
        add(cfg.genome_reports, "Genome reports")
    values = reader(sorted(roles))
    return EncryptionStatus(
        portable=cfg.portable,
        volumes=[Volume(d, roles[d], values.get(d)) for d in sorted(roles)],
    )


def check_encryption(ctx: Context, cfg: MachineConfig, *, what: str) -> str | None:
    """Refuse on a portable machine while BitLocker reports off; else return a warning or None."""
    status = encryption_status(ctx, cfg)
    if status.ok:
        return None
    bad = ", ".join(f"{v.drive} {v.state}" for v in status.problems)
    if cfg.portable:
        raise GateRefused(
            f"{what} refused: this machine is marked portable, and BitLocker reports {bad}. "
            "Turn on BitLocker (or Device Encryption on Windows Home) and try again."
        )
    return f"warning: BitLocker reports {bad}. This desktop's risk is accepted, so Diagnoser only warns."


def require_agent_settings(cfg: MachineConfig, *, what: str) -> None:
    if not cfg.agent_settings.confirmed:
        raise GateRefused(
            f"{what} refused: on this machine the owner hasn't yet confirmed that Claude's model-training "
            "setting and Antigravity's Enable Telemetry are off. The owner confirms it on the page "
            "(`uv run diagnoser serve`, then Agent data settings)."
        )
