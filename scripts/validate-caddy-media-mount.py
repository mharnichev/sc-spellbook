"""Allow only the read-only published-media mount in a Caddy runtime release."""
from pathlib import Path
import sys

ANCHOR = "      - /opt/soulcuts/data/uploads/images:/srv/media/images:ro\n"
MOUNT = "      - /opt/soulcuts/data/uploads/.published-media:/srv/published-media:ro\n"


def valid(previous: str, candidate: str) -> bool:
    return (
        previous.count(ANCHOR) == 1
        and MOUNT not in previous
        and candidate == previous.replace(ANCHOR, ANCHOR + MOUNT)
    )


if __name__ == "__main__":
    before, after = (Path(arg).read_text() for arg in sys.argv[1:3])
    if not valid(before, after):
        raise SystemExit("Caddy-only release contains an unexpected Compose change.")
