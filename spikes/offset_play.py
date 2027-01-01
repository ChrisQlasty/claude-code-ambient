"""Play an event's effects with a start delay per device, to film them deliberately out of sync.

    uv run python spikes/offset_play.py Stop lines=0 mouse=0.4 keyboard=0.8

Uses the real config and engine (lock, snapshot, play, restore) but changes neither.
"""

import sys
import time
from concurrent.futures import ThreadPoolExecutor

from ambient import paths
from ambient.config import load_config
from ambient.engine import play_on_device, resolve


def main() -> None:
    event, *pairs = sys.argv[1:]
    delays = {name: float(value) for name, _, value in (pair.partition("=") for pair in pairs)}
    config = load_config(paths.config_file())
    plan = resolve(config, event)  # type: ignore[arg-type]
    if unknown := delays.keys() - plan.keys():
        sys.exit(f"not used by {event}: {', '.join(sorted(unknown))}")

    def play(device: str) -> bool:
        time.sleep(delays.get(device, 0.0))
        return play_on_device(device, config.devices[device], plan[device])

    with ThreadPoolExecutor(max_workers=max(1, len(plan))) as pool:
        results = dict(zip(plan, pool.map(play, plan), strict=True))
    print(results)
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()
