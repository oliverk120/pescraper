"""
PE Website Scraper — Main CLI entry point.

Usage:
    python main.py                          # Run all stages on test CSV
    python main.py --input full             # Run all stages on full CSV (1209 URLs)
    python main.py --input test             # Run all stages on test CSV (15 URLs)
    python main.py --stage 1               # Run only URL normalization
    python main.py --stage 2               # Run only crawling (resumes where left off)
    python main.py --stage 3               # Run only export
    python main.py --max-firms 50          # Limit to first N firms
    python main.py --reset                 # Delete database and start fresh
"""

import argparse
import sys
import time
from pathlib import Path

# Add project dir to path
sys.path.insert(0, str(Path(__file__).parent.resolve()))

from config import (
    DB_PATH,
    INPUT_CSV_FULL,
    INPUT_CSV_TEST,
    OUTPUT_DIR,
    DATA_DIR,
)
from models import init_db
from stage1_normalize import run_stage1
from stage2_crawl import run_stage2
from stage3_export import run_stage3


def main():
    parser = argparse.ArgumentParser(description="PE Website Scraper")
    parser.add_argument(
        "--input", choices=["test", "full"], default="test",
        help="Which CSV to use: 'test' (15 URLs) or 'full' (1209 URLs)",
    )
    parser.add_argument(
        "--stage", type=int, choices=[1, 2, 3], default=None,
        help="Run only a specific stage (1=normalize, 2=crawl, 3=export). Default: all.",
    )
    parser.add_argument(
        "--max-firms", type=int, default=0,
        help="Limit crawling to first N pending firms (0=unlimited).",
    )
    parser.add_argument(
        "--reset", action="store_true",
        help="Delete the database and start fresh.",
    )
    args = parser.parse_args()

    # Select input CSV
    csv_path = INPUT_CSV_TEST if args.input == "test" else INPUT_CSV_FULL
    if not csv_path.exists():
        print(f"ERROR: Input file not found: {csv_path}")
        sys.exit(1)

    print(f"Input: {csv_path.name}")
    print(f"Database: {DB_PATH}")
    print()

    # Reset if requested
    if args.reset:
        if DB_PATH.exists():
            DB_PATH.unlink()
            print("Database deleted.")

    # Ensure data directory exists
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # Initialize database
    conn = init_db(DB_PATH)

    stages_to_run = [args.stage] if args.stage else [1, 2, 3]

    try:
        # Stage 1: URL Normalization
        if 1 in stages_to_run:
            print("=" * 60)
            print("STAGE 1: URL Normalization")
            print("=" * 60)
            start = time.time()
            stats = run_stage1(conn, csv_path)
            elapsed = time.time() - start

            print(f"  Total lines:  {stats['total_lines']}")
            print(f"  Valid URLs:   {stats['valid']}")
            print(f"  Invalid:      {stats['invalid']}")
            print(f"  Duplicates:   {stats['duplicates']}")
            print(f"  Inserted:     {stats['inserted']}")
            print(f"  Time: {elapsed:.1f}s")
            print()

        # Stage 2: Crawling
        if 2 in stages_to_run:
            print("=" * 60)
            print("STAGE 2: Crawling & Page Discovery")
            print("=" * 60)
            start = time.time()
            stats = run_stage2(conn, args.max_firms)
            elapsed = time.time() - start

            print(f"\nCrawl complete.")
            for k, v in stats.items():
                print(f"  {k}: {v}")
            print(f"  Time: {elapsed:.1f}s")
            print()

        # Stage 3: Export
        if 3 in stages_to_run:
            print("=" * 60)
            print("STAGE 3: Export to Excel")
            print("=" * 60)
            start = time.time()
            output_path = run_stage3(conn, OUTPUT_DIR)
            elapsed = time.time() - start

            print(f"  Output: {output_path}")
            print(f"  Time: {elapsed:.1f}s")
            print()

    finally:
        conn.close()

    print("Done!")


if __name__ == "__main__":
    main()
