"""The brief that a practice machine would give now, for a person who never made one.

    python -m playtest.make_brief <world folder> <YYYY-MM-DD> <pdf>

It works on a copy, so the person's own machine stays as they left it. What stops it is printed in one line.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from datetime import datetime, time
from pathlib import Path


def main(argv: list[str]) -> int:
    base, day, pdf = Path(argv[0]).resolve(), datetime.fromisoformat(argv[1]), Path(argv[2]).resolve()
    from playtest import clock

    clock.install(datetime.combine(day, time(23)))  # after everything that was entered that day
    from diagnoser import brief, rebuild
    from diagnoser.errors import UserError
    from playtest.practice import seal
    from playtest.signals import token_of
    from playtest.world import World

    with tempfile.TemporaryDirectory(prefix="brief-", ignore_cleanup_errors=True) as folder:
        world = World(Path(folder).resolve() / "pc")
        shutil.copytree(base, world.base)
        seal(world)
        ctx = world.context()
        cfg = ctx.require()
        cfg.data_root, cfg.raw_roots = world.data_root, {"r1": world.medical}  # the copy's, not the ones it was copied from
        ctx.save(cfg)
        token = token_of(world)
        if token is None:
            print("nobody was ever added to the program")
            return 1
        try:
            rebuild.run_rebuild(ctx, cfg)
            made, _counts = brief.render(cfg, ctx.cache_db, token)
        except UserError as exc:
            print(exc)
            return 1
        shutil.copyfile(made, pdf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
