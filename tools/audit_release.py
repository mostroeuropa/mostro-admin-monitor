"""Check repository history and workspace for common sensitive material.

Report only a rule and object identifier. Synthetic fixtures and context
still require manual review before a visibility change.
"""

import os
from pathlib import Path
import re
import subprocess
import sys

RULES = {
    "private-key": rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
    "telegram-token": rb"(?<!\d)\d{7,14}:[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_-])",
    "github-token": rb"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{60,})\b",
    "aws-key": rb"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "nostr-secret": rb"\bnsec1[02-9ac-hj-np-z]{50,}\b",
    "bolt11": rb"\bln(?:bc|tb|bcrt)[0-9a-z]+1[02-9ac-hj-np-z]{65,}\b",
    "payment-hash-candidate": rb"\b[0-9a-fA-F]{64}\b",
    "email-candidate": rb"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}",
    "non-example-ipv4": rb"\b(?!(?:127\.0\.0\.|192\.0\.2\.|198\.51\.100\.|203\.0\.113\.|0\.0\.0\.)\d+\b)(?:\d{1,3}\.){3}\d{1,3}\b",
    "certificate": rb"-----BEGIN " rb"CERTIFICATE-----",
    "credential-url": rb"https?://[^/\s:@]+:[^/\s@]+@",
    "home-directory": rb"/home/(?!example\b)[A-Za-z0-9_.-]+/",
    "operator-hostname": rb"\b(?:vmi\d{4,}|[a-z0-9-]+\.(?:zerotier|internal|lan))\b",
    "macaroon-base64": rb"\b(?:AgEDbG5k|MDAxY2xvY2F0aW9u)[A-Za-z0-9+/=]{25,}",
    "literal-secret": rb"(?im)^\s*(?:password|api[_-]?key|bot[_-]?token|telegram[_-]?token)\s*=\s*['\"]?(?![<'\"]?(?:example|placeholder|replace|your|test))[^\s'\"<>]{15,}",
}
PUBLIC_EMAILS = {
    b"mostroeuropa@users.noreply.github.com",
    b"320993947+mostroeuropa@users.noreply.github.com",
}
COMMIT_IDENTITY = re.compile(rb"^(?:MostroEuropa(?: P2P)?|mostroeuropa) <([^>]+)> \d+ [+-]\d{4}$")


def git(*args):
    return subprocess.check_output(["git", *args])


def scan(data):
    findings = set()
    if b"\x00" in data:
        findings.add("binary")
    for rule, pattern in RULES.items():
        matches = re.findall(pattern, data)
        if rule == "email-candidate":
            matches = [email for email in matches
                       if email.lower() not in PUBLIC_EMAILS | {b"noreply@" b"github.com"} and email.lower().split(b"@")[-1] not in {b"example.com", b"example.org", b"example.net"}
                       and not email.lower().endswith((b".invalid", b".example", b".test", b".localhost"))]
        if matches:
            findings.add(rule)
    return findings


def findings():
    for line in git("rev-list", "--objects", "--all").splitlines():
        object_id = line.split(maxsplit=1)[0].decode("ascii")
        kind = git("cat-file", "-t", object_id).strip()
        if kind == b"blob":
            for rule in scan(git("cat-file", "blob", object_id)):
                yield rule, object_id
        elif kind == b"commit":
            raw = git("cat-file", "commit", object_id)
            headers, _, message = raw.partition(b"\n\n")
            for field in (b"author ", b"committer "):
                line = next((h for h in headers.splitlines() if h.startswith(field)), b"")
                match = COMMIT_IDENTITY.fullmatch(line[len(field):])
                identity = line[len(field):]
                github_merge = (
                    field == b"committer "
                    and identity.startswith(b"GitHub <noreply@" b"github.com> ")
                    and len([h for h in headers.splitlines() if h.startswith(b"parent ")]) == 2
                    and headers.count(b"gpgsig ") == 1
                )
                if not github_merge and (
                    not match or match[1].lower() not in PUBLIC_EMAILS
                ):
                    yield "commit-identity", object_id
            for rule in scan(message):
                yield rule, object_id

    for directory, subdirs, files in os.walk("."):
        subdirs[:] = [d for d in subdirs if d != ".git"]
        for filename in files:
            path = Path(directory, filename)
            if path.is_symlink() or not path.is_file():
                yield "non-regular-workspace-file", "workspace"
                continue
            for rule in scan(path.read_bytes()):
                yield rule, git("hash-object", "--", str(path)).decode().strip()


if __name__ == "__main__":
    matches = sorted(set(findings()))
    for rule, location in matches:
        print(f"{rule} {location}")
    print(f"Audit findings: {len(matches)}")
    sys.exit(bool(matches))
