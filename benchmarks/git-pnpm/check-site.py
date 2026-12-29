"""Check the site's phase selector against the benchmark CSV."""
import csv
from html.parser import HTMLParser
from pathlib import Path
from statistics import median

here = Path(__file__).resolve().parent


class Chart(HTMLParser):
    def __init__(self):
        super().__init__()
        self.times = []
        self.totals = []
        self.in_bar = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs).get("data-seconds")
        if values:
            self.times.append([float(t) for t in values.split()])
            self.in_bar = True

    def handle_data(self, data):
        if self.in_bar and data.endswith(" s"):
            self.totals.append(data)
            self.in_bar = False


chart = Chart()
chart.feed((here.parents[1] / "docs/index.html").read_text())
with (here / "results.csv").open() as source:
    runs = list(csv.DictReader(source))

expected = []
for name in (
    "Boxcrane",
    "Colima",
    "Apple container",
    "Ryzen Linux",
    "Docker Desktop",
    "OrbStack",
    "Native macOS",
):
    rows = [r for r in runs if r["machine"] == name]
    assert len(rows) == 7, name
    expected.append([median(float(r[key]) for r in rows)
                     for key in ("full_cycle_s", "clean_s", "install_s")])

assert chart.times == expected, (chart.times, expected)
assert chart.totals == [f"{times[0]:.2f} s" for times in expected], chart.totals
