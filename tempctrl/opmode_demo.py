"""Hardware-free command-line demonstration of operating mode transitions."""

import argparse
import sys
from collections.abc import Sequence

from tempctrl.event_queue import EventQueue
from tempctrl.opmode_config import OpModeConfig
from tempctrl.opmode_manager import OpModeManager
from tempctrl.worker_manager import WorkerManager


_TIMEOUT = 5.0


def main(argv: Sequence[str] | None = None) -> int:
    """Run a finite sequence of events and shut down all configured workers."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", help="path to the operating-mode YAML configuration")
    parser.add_argument("events", nargs="*", help="event names in processing order")
    args = parser.parse_args(argv)

    workers = None
    manager = None
    processing_error = None
    cleanup_error = None
    try:
        config = OpModeConfig.from_file(args.config)
        workers = WorkerManager(config.worker_ids)
        events = EventQueue()
        manager = OpModeManager(config, workers, events)
        manager.start(timeout=_TIMEOUT)
        print(f"Initial mode: {manager.current_mode}")

        for event in args.events:
            events.put(event)
        for event in args.events:
            if not manager.process_one(timeout=0, transition_timeout=_TIMEOUT):
                raise RuntimeError(f"No queued event available for {event!r}.")
            print(f"{event}: {manager.current_mode}")
    except Exception as error:
        processing_error = error
    finally:
        if workers is not None:
            try:
                complete = (
                    manager.shutdown(timeout=_TIMEOUT)
                    if manager is not None
                    else workers.shutdown(timeout=_TIMEOUT)
                )
                if not complete:
                    raise RuntimeError("Worker shutdown did not complete.")
            except Exception as error:
                cleanup_error = error

    if processing_error is not None:
        print(f"Error: {processing_error}", file=sys.stderr)
    if cleanup_error is not None:
        print(f"Shutdown error: {cleanup_error}", file=sys.stderr)
    return 1 if processing_error is not None or cleanup_error is not None else 0


if __name__ == "__main__":
    raise SystemExit(main())
