"""`python -m demo` starts the demo site and keeps it running until Ctrl+C."""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from demo.site import DemoError, running_site


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="aftercheck-demo-", ignore_cleanup_errors=True) as folder:
        try:
            with running_site(Path(folder)) as site:
                config = site.config()
                offers = site.root / "releases" / "offers.json"
                print(f"site:     {site.url}")
                print(f"settings: {config}")
                print(f'updates:  write e.g. {{"plugin": "1.2.0"}} into {offers}')
                print("Ctrl+C stops the site and deletes it.", flush=True)
                while True:
                    time.sleep(1)
        except KeyboardInterrupt:
            return 0
        except DemoError as error:
            print(error, file=sys.stderr)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
