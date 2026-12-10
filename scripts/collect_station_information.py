
import json
import logging
import os
import subprocess
import sys

from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen


# --------------------------------------------------
# 1. Project paths and configuration
# --------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parent.parent

INFO_DIR = (
    PROJECT_ROOT / "data" / "raw" / "gbfs" / "station_information"
)

LOG_DIR = PROJECT_ROOT / "logs"

LOADER_SCRIPT = PROJECT_ROOT / "scripts" / "load_stations.py"

INFO_URL = (
    "https://gbfs.lyft.com/gbfs/2.3/chi/en/station_information.json"
)

INFO_DIR.mkdir(parents=True, exist_ok=True)
LOG_DIR.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------
# 2. Configure logging
# --------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(
            LOG_DIR / "station_information_collector.log",
            encoding="utf-8"
        ),
        logging.StreamHandler(),
    ],
)

logger = logging.getLogger(__name__)


# --------------------------------------------------
# 3. Download and validate the feed
# --------------------------------------------------

def download_information_feed():

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")

    output_file = INFO_DIR / f"station_information_{timestamp}.json"
    temp_file = output_file.with_suffix(".json.tmp")

    request = Request(
        INFO_URL,
        headers={"User-Agent": "DivvyWorkbench/1.0"}
    )

    logger.info("Downloading station information feed...")

    try:
        with urlopen(request, timeout=60) as response:
            raw_data = response.read()

        feed = json.loads(raw_data)

        stations = feed["data"]["stations"]

        if not isinstance(stations, list) or not stations:
            raise ValueError("Feed contains no station records.")

        station_ids = [
            station["station_id"] for station in stations
        ]

        if len(station_ids) != len(set(station_ids)):
            raise ValueError("Duplicate station IDs found.")

        for station in stations:
            required_fields = [
                "station_id",
                "name",
                "lat",
                "lon",
            ]

            for field in required_fields:
                if field not in station:
                    raise ValueError(
                        f"Station record missing required field: {field}"
                    )

        if "last_updated" not in feed or "version" not in feed:
            raise ValueError("Feed metadata is incomplete.")

        # Save to a temporary file first.
        # Rename only after download and validation succeed.
        temp_file.write_bytes(raw_data)
        os.replace(temp_file, output_file)

        logger.info("Download successful.")
        logger.info("Stations found: %s", f"{len(stations):,}")
        logger.info("File saved: %s", output_file.name)

        return output_file

    finally:
        if temp_file.exists():
            temp_file.unlink()


# --------------------------------------------------
# 4. Run the database ingestion script
# --------------------------------------------------

def load_information_feed(info_file):

    logger.info("Starting PostgreSQL ingestion...")

    result = subprocess.run(
        [
            sys.executable,
            str(LOADER_SCRIPT),
            str(info_file),
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )

    if result.stdout.strip():
        logger.info("Loader output:\n%s", result.stdout.strip())

    if result.stderr.strip():
        logger.info("Loader messages:\n%s", result.stderr.strip())

    if result.returncode != 0:
        raise RuntimeError(
            f"Database ingestion failed with exit code "
            f"{result.returncode}."
        )

    logger.info("Database ingestion successful.")


# --------------------------------------------------
# 5. Main collection process
# --------------------------------------------------

def main():

    logger.info("=" * 55)
    logger.info("NEW STATION INFORMATION COLLECTION")
    logger.info("=" * 55)

    try:
        info_file = download_information_feed()

        load_information_feed(info_file)

        logger.info("COLLECTION COMPLETED SUCCESSFULLY.")
        logger.info("=" * 55)

        return 0

    except Exception:
        logger.exception("COLLECTION FAILED.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
