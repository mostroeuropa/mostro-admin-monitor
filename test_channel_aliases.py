import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import subprocess
import accounting


class ChannelAliasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.rpc = SimpleNamespace(command=["lncli"])
        p = patch.object(accounting, "STATE", self.state)
        p.start()
        self.addCleanup(p.stop)

    def test_new_and_historical_channels(self):
        path = self.state / "channel_aliases.json"
        path.write_text(json.dumps({"100": "Old peer"}))
        response = {"channels": [
            {"scid": "200", "chan_id": "abcdef",
             "peer_alias": "New peer"},
            {"chan_id": "300", "peer_alias": "Legacy peer"}
        ]}
        with patch.object(accounting.subprocess, "run",
                          return_value=SimpleNamespace(
                              stdout=json.dumps(response))):
            result = accounting.channel_aliases(self.rpc)
        self.assertEqual(result, {
            "100": "Old peer",
            "200": "New peer",
            "300": "Legacy peer"
        })
        self.assertEqual(json.loads(path.read_text()), result)

    def test_permission_denied_preserves_cache(self):
        path = self.state / "channel_aliases.json"
        path.write_text(json.dumps({"100": "Old peer"}))
        with patch.object(accounting.subprocess, "run",
                          side_effect=subprocess.CalledProcessError(
                              1, "lncli")):
            self.assertEqual(accounting.channel_aliases(self.rpc),
                             {"100": "Old peer"})

    def test_timeout_without_cache(self):
        with patch.object(accounting.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired(
                              "lncli", 3)):
            self.assertEqual(accounting.channel_aliases(self.rpc), {})
