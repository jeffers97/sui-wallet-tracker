# Sui New Wallet Tracker

How many of the wallets using the [Sui](https://sui.io) blockchain each day are brand new? This tool samples real transactions, looks up when each wallet first appeared, and turns the answer into a chart, a CSV and an optional [Dune](https://dune.com) table.

```mermaid
%%{init: {"themeVariables": {"xyChart": {"plotColorPalette": "#257de0"}}}}%%
xychart-beta
    title "New wallets as a share of sampled Sui wallets, December 2026"
    x-axis "Day (December)" ["14", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27"]
    y-axis "New wallets (%)" 0 --> 20
    line [1.77, 3.25, 2.35, 3.17, 2.59, 2.91, 2.76, 2.35, 16.5, 9.49, 9.47, 7.35, 11.29, 7.11]
```

The numbers behind this chart are in [examples/sui_new_wallets.csv](examples/sui_new_wallets.csv).

**What this sample shows:** from December 14 to 21, 2026, about 2 to 3% of sampled wallets were new each day. On December 22 it jumped to 16.5%. Of 40 new wallets checked from that day, 37 made their first transaction by calling the same contract function, `campaign::log_user_activity`. That points to a single campaign rather than broad growth.

## How it works

1. **Extract:** picks checkpoints spread evenly across each day and collects the wallets that sent transactions in them, using Sui's public GraphQL API.
2. **Transform:** looks up each wallet's first sent transaction. If it happened that day, the wallet counts as new.
3. **Load:** saves results to SQLite, then writes a CSV and a chart. It can also upload the CSV to Dune.

Finished days are stored in SQLite, so repeat runs only fetch what's missing.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

## Usage

```bash
# The last 7 finished days, saved to output/
python3 sui_wallet_tracker.py

# More days, with a bigger sample
python3 sui_wallet_tracker.py --days 30 --checkpoints 600
```

To upload to Dune, set your API key in the shell. Never put it in the code.

```bash
export DUNE_API_KEY="your_key"
python3 sui_wallet_tracker.py --dune-table sui_new_wallets
```

Each upload **replaces** the data in that table. Tables are public unless you add `--private`.

## Reading the numbers

- These are **estimates from a sample**, not a count of every new wallet. Small day-to-day changes can be noise.
- Busy wallets, including bots, are more likely to be sampled than quiet ones, so the true share of new wallets may differ.
- A "day" is one Sui epoch: about 24 hours, currently starting just after midnight UTC.
- One person can own many wallets, so a new wallet isn't always a new user.

## Tests

```bash
python3 -m pip install pytest
python3 -m pytest
```
