"""Test suite configuration: automated tests never report production telemetry."""

import os

os.environ["ASUS_TELEMETRY_ENABLED"] = "0"
