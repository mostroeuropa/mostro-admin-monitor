"""Merge an authorized local lncli listchannels export into a private alias map."""
import argparse
import json
import os
from pathlib import Path
import tempfile


def merge(existing, snapshot):
    if not isinstance(existing, dict) or not isinstance(snapshot["channels"], list):
        raise ValueError("Invalid channel map or listchannels response")
    result = dict(existing)
    added = 0
    for channel in snapshot["channels"]:
        cid = str(channel["chan_id"])
        alias = channel.get("peer_alias")
        if not cid.isascii() or not cid.isdecimal() or not 0 < int(cid) < 2**64:
            raise ValueError("Invalid channel ID")
        if isinstance(alias, str) and 0 < len(alias.strip()) <= 128 and all(c.isprintable() for c in alias):
            result[str(int(cid))] = alias.strip()
            added += 1
    if not added:
        raise ValueError("No usable channel aliases; existing map unchanged")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    import sys
    existing = json.loads(args.output.read_text()) if args.output.exists() else {}
    result = merge(existing, json.load(sys.stdin))
    os.umask(0o077)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=args.output.parent, delete=False) as f:
            temp = Path(f.name)
            json.dump(result, f, ensure_ascii=False, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, args.output)
        print(f"Alias map updated: {len(result)} channels")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
