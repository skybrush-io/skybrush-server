from collections.abc import Iterable
from datetime import datetime, timezone

from pytest import MonkeyPatch, approx

from flockwave.server.ext import kp_index

NOAA_RESPONSE = """\
:Product: Daily Geomagnetic Data          DGD.txt
:Issued: 1530 UT 24 Dec 2026
#
#                Middle Latitude        High Latitude            Estimated
#              - Fredericksburg -     ---- College ----      --- Planetary ---
#  Date        A     K-indices        A     K-indices        A     K-indices
2026 12 23    11  0 0 1 1 3 4 3 4    22  0 0 0 2 5 6 4 3    16   0.67  0.67  1.33  1.67  3.33  4.67  3.67  4.33
2026 12 24    -1  4 5 4 4 4-1-1-1    -1  3 5 6 6 7-1-1-1    37   4.33  5.67  4.67  4.00  4.67 -1.00 -1.00 -1.00
"""


def timestamp(day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(2026, 12, day, hour, minute, tzinfo=timezone.utc).timestamp())


async def test_fetch_kp_index_from_noaa(monkeypatch: MonkeyPatch):
    async def fetch(url: str) -> Iterable[str]:
        return NOAA_RESPONSE.split("\n")

    monkeypatch.setattr(kp_index, "_fetch_text_file_from_http", fetch)

    data = await kp_index._fetch_kp_index_from_noaa()

    assert data.min_timestamp == timestamp(23, 0)

    # Exact values at the midpoints of the intervals
    assert data.get_kp_index_for(timestamp(23, 1, 30)) == approx(0.67)
    assert data.get_kp_index_for(timestamp(23, 16, 30)) == approx(4.67)
    assert data.get_kp_index_for(timestamp(23, 22, 30)) == approx(4.33)
    assert data.get_kp_index_for(timestamp(24, 4, 30)) == approx(5.67)

    # Intervals with no estimate yet are skipped so the last valid one is used
    assert data.get_kp_index_for(timestamp(24, 13, 30)) == approx(4.67)
    assert data.get_kp_index_for(timestamp(24, 22, 30)) == approx(4.67)
