#!/usr/bin/env python3
"""Return one count from the fictional ticket board."""

import argparse

parser = argparse.ArgumentParser()
parser.add_argument("selection", choices=["open", "unfinished"])
selection = parser.parse_args().selection
statuses = ("Open", "In progress", "Review", "Done")
count = statuses.count("Open") if selection == "open" else sum(status != "Done" for status in statuses)
print(f"Demo ticket count ({selection}): {count}")
