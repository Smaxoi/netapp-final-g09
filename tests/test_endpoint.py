"""S12: real TCP reachability, failure reporting and evidence preservation."""

import contextlib
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.check_endpoint import check_endpoint, main


class EndpointTests(unittest.TestCase):
    def test_open_port_connects_without_sending_a_message(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(2)
            port = listener.getsockname()[1]
            result = check_endpoint("127.0.0.1", port, timeout=2)
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(2)
                self.assertEqual(conn.recv(1), b"")
        self.assertTrue(result["ok"])
        self.assertEqual(result["peer"], {"host": "127.0.0.1", "port": port})
        self.assertGreaterEqual(result["elapsed_seconds"], 0)
        self.assertIn("checked_at_utc", result)

    def test_closed_port_returns_failure(self):
        # A bound but non-listening socket reserves the port during the test.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            result = check_endpoint("127.0.0.1", port, timeout=2)
        self.assertFalse(result["ok"])
        self.assertIn("error", result)
        self.assertNotIn("peer", result)

    def test_timeout_and_dns_errors_are_reported(self):
        for error in (TimeoutError("timed out"), socket.gaierror("name not found")):
            with self.subTest(error=type(error).__name__):
                with patch("tools.check_endpoint.socket.create_connection", side_effect=error):
                    result = check_endpoint("example.invalid", 5040)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["type"], type(error).__name__)

    def test_main_saves_success_evidence_without_overwriting(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            path = Path(temp) / "evidence" / "tcp.json"
            args = ["--host", "127.0.0.1", "--port", str(port), "--output", str(path)]
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main(args), 0)
            original = path.read_text(encoding="utf-8")
            self.assertEqual(json.loads(original), json.loads(stdout.getvalue()))
            with patch("tools.check_endpoint.check_endpoint", return_value={"ok": False}):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                    main(args)
            self.assertEqual(caught.exception.code, 2)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_main_failure_exit_code_and_json(self):
        failure = {"ok": False, "error": {"type": "TimeoutError", "message": "timed out"}}
        stdout = io.StringIO()
        with patch("tools.check_endpoint.check_endpoint", return_value=failure):
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(main(["--host", "example.invalid"]), 1)
        self.assertEqual(json.loads(stdout.getvalue()), failure)

    def test_invalid_ports_and_timeouts_are_rejected_before_network_access(self):
        for options in (["--port", "0"], ["--port", "65536"], ["--port", "x"],
                        ["--timeout", "0"], ["--timeout", "nan"], ["--timeout", "inf"]):
            with self.subTest(options=options):
                with patch("tools.check_endpoint.check_endpoint") as check:
                    with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                        main(["--host", "127.0.0.1", *options])
                    self.assertEqual(caught.exception.code, 2)
                    check.assert_not_called()


if __name__ == "__main__":
    unittest.main()
