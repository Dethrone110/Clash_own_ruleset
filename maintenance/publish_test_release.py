"""Publish an isolated routing-v2 test release to its dedicated branch."""

import argparse
from pathlib import Path

import publish


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("build-test"))
    parser.add_argument("--branch", default="test/routing-v2-dist")
    args = parser.parse_args()
    files = {
        str(path.relative_to(args.output)): path.read_text()
        for path in sorted(args.output.rglob("*"))
        if path.is_file()
    }
    if not files:
        raise RuntimeError(f"No release files found in {args.output}")
    publish.publish(args.branch, files)


if __name__ == "__main__":
    main()
