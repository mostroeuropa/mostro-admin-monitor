# Operator console preview

The optional dashboard uses Python 3.11+ and the standard library. It reads the accounting summary and monitor trade history; it does not contact LND, send Telegram messages or modify the database.

Run as an unprivileged operator with read access to both files:

```sh
python3 dashboard.py --summary /var/lib/mostro-accounting-output/summary.json --history /var/lib/mostro-admin-monitor/admin_events.db
```

From your workstation, open an SSH tunnel:

```sh
ssh -N -L 8765:127.0.0.1:8765 operator@example.org
```

Visit http://localhost:8765. The preview has no application authentication. Do not expose it through a public reverse proxy or run it on a host with untrusted local users. Stop the process with Ctrl-C.

Accounting periods are provided by the existing collector. Coverage is lifetime coverage. The latest 100 observed trades are independent of the accounting period. Net revenue excludes infrastructure costs and taxes. Channel attribution and custom periods are not implemented yet.

The dashboard is experimental and is not part of the default installation.
