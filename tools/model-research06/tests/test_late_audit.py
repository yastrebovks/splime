"""Regressions from author audit; two original installed REDs retained."""

import unittest
import tempfile
import os
from pathlib import Path
from unittest.mock import patch
from test_transport import Server
from splime_research06.transport import Session
from splime_research06.core import Refusal


class Audit(unittest.TestCase):
    def test_replay_hash_read_is_bounded_if_owned_input_grows(self):
        with tempfile.TemporaryDirectory() as t:
            srv = Server()
            s = Session(Path(t), "fixture-1234567890abcdef", 300000, 4, srv.origin)
            try:
                s.fetch("/good", 4, 10, None, '"v1"', prefix=True)
                p = next(s.root.glob("input-*"))
                original = os.read
                calls = []

                def growing(fd, n):
                    calls.append(n)
                    if len(calls) > 12:
                        raise Refusal("ORACLE_STOP_UNBOUNDED_READ")
                    with p.open("ab") as f:
                        f.write(b"Z")
                    return original(fd, n)

                with patch("os.read", side_effect=growing):
                    with self.assertRaises(Refusal) as e:
                        s.fetch("/good", 4, 10, None, '"v1"', prefix=True)
                self.assertNotEqual(e.exception.code, "ORACLE_STOP_UNBOUNDED_READ")
                self.assertLessEqual(len(calls), 3)
            finally:
                s.close()
                srv.close()

    def test_fixture_origin_revalidated_before_socket(self):
        with tempfile.TemporaryDirectory() as t:
            srv = Server()
            s = Session(Path(t), "fixture-1234567890abcdee", 300000, 4, srv.origin)
            try:
                object.__setattr__(srv.origin, "host", "example.org")
                with patch("socket.socket", side_effect=AssertionError("ORACLE_NONLOOPBACK_SOCKET_ATTEMPT")):
                    with self.assertRaisesRegex(Refusal, "FIXTURE_ORIGIN"):
                        s.fetch("/good", 4, 10, None, '"v1"', prefix=True)
            finally:
                s.close()
                srv.close()
