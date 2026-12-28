"""Estimate how many active Sui wallets are brand new each day.

Samples real transactions from each day, looks up when every sampled wallet
sent its first transaction, and reports the share that were new that day.
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import re
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from dataclasses import astuple, dataclass, fields
from datetime import datetime
from pathlib import Path

import requests

SUI_URL = "https://graphql.mainnet.sui.io/graphql"
DUNE_URL = "https://api.dune.com/api/v1/uploads/csv"
TIMEOUT = 60
CHECKPOINTS_PER_REQUEST = 5
WALLETS_PER_REQUEST = 20
ADDRESS = re.compile(r"0x[0-9a-f]{64}")


class SuiError(Exception):
    """Sui returned an error instead of data."""


@dataclass(frozen=True)
class Epoch:
    """One Sui epoch, which lasts about 24 hours."""

    id: int
    start: str
    first_checkpoint: int
    last_checkpoint: int


@dataclass(frozen=True)
class Day:
    """The result for one epoch."""

    epoch: int
    date: str
    checkpoints_sampled: int
    wallets_sampled: int
    new_wallets: int
    new_share_pct: float


def query_sui(session: requests.Session, query: str, attempts: int = 4) -> dict:
    """Run a GraphQL query, retrying when Sui is busy."""
    for attempt in range(attempts):
        try:
            response = session.post(SUI_URL, json={"query": query}, timeout=TIMEOUT)
            if response.status_code != 429 and response.status_code < 500:
                response.raise_for_status()
                body = response.json()
                if body.get("errors"):
                    raise SuiError(body["errors"][0]["message"])
                return body["data"]
            problem = f"HTTP {response.status_code}"
        except (requests.ConnectionError, requests.Timeout) as error:
            problem = str(error)
        if attempt < attempts - 1:
            time.sleep(2**attempt)
    raise SuiError(f"no answer after {attempts} attempts ({problem})")


def batches(items: list, size: int) -> Iterator[list]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def latest_finished_epoch(session: requests.Session) -> int:
    return query_sui(session, "{ epoch { epochId } }")["epoch"]["epochId"] - 1


def fetch_epoch(session: requests.Session, epoch_id: int) -> Epoch:
    data = query_sui(
        session,
        f"""{{ epoch(epochId: {epoch_id}) {{
            startTimestamp
            first: checkpoints(first: 1) {{ nodes {{ sequenceNumber }} }}
            last: checkpoints(last: 1) {{ nodes {{ sequenceNumber }} }}
        }} }}""",
    )["epoch"]
    return Epoch(
        id=epoch_id,
        start=data["startTimestamp"],
        first_checkpoint=data["first"]["nodes"][0]["sequenceNumber"],
        last_checkpoint=data["last"]["nodes"][0]["sequenceNumber"],
    )


def pick_checkpoints(epoch: Epoch, count: int) -> list[int]:
    """Return checkpoints spread evenly across the epoch."""
    total = epoch.last_checkpoint - epoch.first_checkpoint + 1
    count = min(count, total)
    return [epoch.first_checkpoint + (2 * i + 1) * total // (2 * count) for i in range(count)]


def fetch_senders(session: requests.Session, checkpoints: list[int]) -> set[str]:
    """Return the wallets that sent transactions in these checkpoints."""
    senders = set()
    for batch in batches(checkpoints, CHECKPOINTS_PER_REQUEST):
        parts = [
            f"c{i}: transactions(first: 50, filter: {{atCheckpoint: {checkpoint}, kind: PROGRAMMABLE_TX}})"
            " { nodes { sender { address } } }"
            for i, checkpoint in enumerate(batch)
        ]
        for page in query_sui(session, "{" + " ".join(parts) + "}").values():
            senders.update(node["sender"]["address"] for node in page["nodes"] if node["sender"])
    return senders


def fetch_first_seen(session: requests.Session, wallets: list[str]) -> dict[str, str]:
    """Return the time of each wallet's first sent transaction."""
    first_seen = {}
    for batch in batches(wallets, WALLETS_PER_REQUEST):
        for wallet in batch:
            if not ADDRESS.fullmatch(wallet):
                raise SuiError(f"unexpected wallet address: {wallet!r}")
        parts = [
            f'w{i}: transactions(first: 1, filter: {{sentAddress: "{wallet}"}})'
            " { nodes { effects { timestamp } } }"
            for i, wallet in enumerate(batch)
        ]
        data = query_sui(session, "{" + " ".join(parts) + "}")
        for i, wallet in enumerate(batch):
            first_seen[wallet] = data[f"w{i}"]["nodes"][0]["effects"]["timestamp"]
    return first_seen


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def open_database(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS wallets (address TEXT PRIMARY KEY, first_seen TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS days (
            epoch INTEGER, date TEXT NOT NULL, checkpoints_sampled INTEGER, wallets_sampled INTEGER NOT NULL,
            new_wallets INTEGER NOT NULL, new_share_pct REAL NOT NULL,
            PRIMARY KEY (epoch, checkpoints_sampled)
        );
        """
    )
    return connection


def measure_day(
    session: requests.Session, database: sqlite3.Connection, epoch_id: int, checkpoint_count: int
) -> Day:
    """Measure one epoch, reusing anything already in the database."""
    saved = database.execute(
        "SELECT * FROM days WHERE epoch = ? AND checkpoints_sampled = ?", (epoch_id, checkpoint_count)
    ).fetchone()
    if saved:
        return Day(*saved)

    epoch = fetch_epoch(session, epoch_id)
    checkpoints = pick_checkpoints(epoch, checkpoint_count)
    wallets = sorted(fetch_senders(session, checkpoints))
    if not wallets:
        raise SuiError(f"no wallets found in epoch {epoch_id}")

    known = dict(database.execute("SELECT address, first_seen FROM wallets"))
    found = fetch_first_seen(session, [wallet for wallet in wallets if wallet not in known])
    known.update(found)

    start = parse_time(epoch.start)
    new = sum(parse_time(known[wallet]) >= start for wallet in wallets)
    day = Day(epoch_id, epoch.start[:10], len(checkpoints), len(wallets), new, round(100 * new / len(wallets), 2))
    with database:
        database.executemany("INSERT OR IGNORE INTO wallets VALUES (?, ?)", found.items())
        database.execute("INSERT OR REPLACE INTO days VALUES (?, ?, ?, ?, ?, ?)", astuple(day))
    return day


def to_csv(days: list[Day]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(field.name for field in fields(Day))
    writer.writerows(astuple(day) for day in days)
    return buffer.getvalue()


def save_chart(days: list[Day], path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt

    dates = [datetime.fromisoformat(day.date) for day in days]
    shares = [day.new_share_pct for day in days]
    ink, muted, line = "#191919", "#666666", "#257de0"

    figure, axis = plt.subplots(figsize=(9, 4.5), facecolor="#ffffff")
    axis.set_facecolor("#ffffff")
    axis.plot(dates, shares, color=line, linewidth=2, marker="o", markersize=8, markeredgecolor="#ffffff", markeredgewidth=2)
    axis.annotate(f"{shares[-1]:.1f}%", (dates[-1], shares[-1]), xytext=(10, 0), textcoords="offset points", va="center", color=ink, fontweight="bold")
    axis.margins(x=0.06)
    axis.set_ylim(0, max(max(shares) * 1.25, 1))
    axis.yaxis.set_major_formatter(lambda value, _: f"{value:g}%")
    axis.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=1, maxticks=8, interval_multiples=False))
    axis.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    axis.grid(axis="y", color="#e5e5e5", linewidth=1)
    axis.set_axisbelow(True)
    axis.tick_params(length=0, colors=muted)
    axis.spines[:].set_visible(False)
    average = sum(day.wallets_sampled for day in days) / len(days)
    figure.suptitle("New wallets as a share of active Sui wallets", x=0.02, ha="left", color=ink, fontsize=14, fontweight="bold")
    axis.set_title(
        f"Sampled wallets that sent their first transaction that day (about {average:,.0f} wallets sampled per day)",
        x=0, ha="left", color=muted, fontsize=10, pad=12, transform=axis.transAxes,
    )
    figure.tight_layout()
    figure.savefig(path, dpi=150)
    plt.close(figure)


def upload_to_dune(session: requests.Session, data: str, table: str, api_key: str, private: bool) -> str:
    """Create or replace a Dune table and return its full name."""
    response = session.post(
        DUNE_URL,
        headers={"X-DUNE-API-KEY": api_key},
        json={
            "table_name": table,
            "data": data,
            "description": "Share of sampled Sui wallets that were new each day",
            "is_private": private,
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.json().get("full_name", table)


def positive_int(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError("must be a whole number of at least 1")
    return int(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=positive_int, default=7, help="finished days to report (default: 7)")
    parser.add_argument("--checkpoints", type=positive_int, default=300, help="checkpoints to sample per day (default: 300)")
    parser.add_argument("--output", type=Path, default=Path("output"), help="output folder (default: output)")
    parser.add_argument("--dune-table", metavar="NAME", help="also upload to this Dune table, replacing its data")
    parser.add_argument("--private", action="store_true", help="make the Dune table private")
    args = parser.parse_args(argv)

    api_key = os.environ.get("DUNE_API_KEY")
    if args.dune_table and not api_key:
        parser.error("set DUNE_API_KEY to upload to Dune")

    try:
        args.output.mkdir(parents=True, exist_ok=True)
        with requests.Session() as session, closing(open_database(args.output / "sui_wallets.db")) as database:
            last = latest_finished_epoch(session)
            days = []
            for epoch_id in range(max(0, last - args.days + 1), last + 1):
                day = measure_day(session, database, epoch_id, args.checkpoints)
                print(f"{day.date}: {day.new_wallets} of {day.wallets_sampled} sampled wallets were new ({day.new_share_pct}%)")
                days.append(day)

            data = to_csv(days)
            (args.output / "sui_new_wallets.csv").write_text(data, encoding="utf-8")
            save_chart(days, args.output / "sui_new_wallets.png")
            print(f"Saved the CSV, chart and database in {args.output}")
            if args.dune_table:
                print(f"Uploaded to Dune table {upload_to_dune(session, data, args.dune_table, api_key, args.private)}")
    except (SuiError, requests.RequestException, OSError, sqlite3.Error) as error:
        print(f"Failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
