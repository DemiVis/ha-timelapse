"""Entry point.

    python -m app            run the service
    python -m app selftest   check cameras, MQTT and encoder speed, then exit
    python -m app purge      remove every MQTT entity this install created, then exit
    python -m app bitratetest [seconds=600] [interval=2]
                             capture once, encode the same frames at 15/20/30/40/60 Mbps caps
"""

from __future__ import annotations

import asyncio
import logging
import sys

from . import naming
from .options import OptionsError, load_options


def main() -> int:
    try:
        opts = load_options()
    except OptionsError as e:
        if len(sys.argv) > 1 and sys.argv[1] != "run":
            print(f"Configuration error: {e}", file=sys.stderr)
            return 2
        from .setup_page import serve
        logging.basicConfig(format=f"%(asctime)s %(levelname)-7s [{naming.ID}] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        asyncio.run(serve(str(e)))
        return 0
    logging.basicConfig(
        level=getattr(logging, opts.log_level.upper(), logging.INFO),
        format=f"%(asctime)s %(levelname)-7s [{naming.ID}] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S")
    for noisy in ("httpx", "httpcore"):     # they log every address, and some cameras have their login in it
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"

    if cmd == "selftest":
        from .selftest import run_selftest
        return asyncio.run(run_selftest(opts))
    if cmd == "bitratetest":
        from .selftest import run_bitrate_test
        secs = int(sys.argv[2]) if len(sys.argv) > 2 else 600
        interval = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
        return asyncio.run(run_bitrate_test(opts, secs, interval))

    from .service import Service
    svc = Service(opts)

    if cmd == "purge":
        async def purge() -> int:
            await svc.start()
            if svc.bridge is None:
                logging.error("No MQTT broker, so there are no entities to remove")
                return 1
            task = asyncio.create_task(svc.bridge.run_forever())
            svc.bridge.on_rediscover = None
            await asyncio.wait_for(svc.bridge.connected.wait(), 30)
            n = await svc.bridge.purge_all()
            logging.info("Removed %d entities", n)
            task.cancel()
            return 0
        return asyncio.run(purge())

    if cmd != "run":
        print(__doc__)
        return 2
    try:
        asyncio.run(svc.run())
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
