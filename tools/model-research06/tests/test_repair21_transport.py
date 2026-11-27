"""R21-01 real files/SQLite/loopback, deterministic storage faults, no payloads."""

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from test_transport import Server
from splime_research06 import transport
from splime_research06.core import Refusal


class FaultDB:
    def __init__(self, db, sql, mode):
        self.db, self.sql, self.mode = db, sql, mode
        self.pending = self.fired = False

    def __getattr__(self, name):
        return getattr(self.db, name)

    def execute(self, sql, *args):
        if sql.startswith(self.sql) and not self.fired:
            if self.mode == "execute":
                self.fired = True
                raise sqlite3.OperationalError("R21 controlled execute failure")
            self.pending = True
        return self.db.execute(sql, *args)

    def commit(self):
        if self.pending and not self.fired:
            self.fired = True
            self.pending = False
            if self.mode == "commit-after":
                self.db.commit()
            raise sqlite3.OperationalError("R21 controlled binding/credit/finish commit failure")
        return self.db.commit()


class RepairTransport(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)

    def setup_session(self):
        server = Server()
        self.addCleanup(server.close)
        name = "fixture-" + uuid.uuid4().hex[:16]
        session = transport.Session(self.parent, name, 300000, 16, server.origin)
        self.addCleanup(session.close)
        return server, session, name

    def fetch(self, s, **kw):
        return s.fetch("/good", 4, 10, None, '"v1"', prefix=True, **kw)

    def track(self):
        actual = os.open
        self.opened = []

        def opening(name, flags, *a, **kw):
            fd = actual(name, flags, *a, **kw)
            if str(name).startswith("input-") and flags & os.O_EXCL:
                st = os.fstat(fd)
                self.opened.append((fd, st.st_dev, st.st_ino))
            return fd

        return patch.object(transport.os, "open", opening)

    def closed(self):
        for fd, dev, ino in self.opened:
            try:
                s = os.fstat(fd)
            except OSError:
                continue
            self.assertNotEqual((s.st_dev, s.st_ino), (dev, ino), "open or deleted-inode input FD")

    def test_binding_written_finish_before_and_lost_commit_ack(self):
        for sql in [
            "UPDATE resources SET inode=",
            "UPDATE resources SET written=",
            "UPDATE resources SET state='complete'",
        ]:
            for mode in ["execute", "commit-before", "commit-after"]:
                with self.subTest(sql=sql, mode=mode):
                    srv, s, name = self.setup_session()
                    s.db = FaultDB(s.db, sql, mode)
                    with self.track(), self.assertRaises(sqlite3.OperationalError) as raised:
                        self.fetch(s)
                    self.closed()
                    self.assertTrue(any("cleanup:" in n for n in raised.exception.__notes__))
                    debit = s.db.execute("SELECT debit FROM policy").fetchone()[0]
                    attempts = s.db.execute("SELECT attempts FROM resources").fetchone()[0]
                    self.assertGreaterEqual(debit, 16384)
                    self.assertEqual(attempts, 1)
                    complete = sql.endswith("state='complete'") and mode == "commit-after"
                    self.assertEqual(len(list(s.root.glob("input-*"))), int(complete))
                    s.close()
                    self.closed()
                    nxt = transport.Session(self.parent, name, 300000, 16, srv.origin, reopen=True)
                    self.addCleanup(nxt.close)
                    r = self.fetch(nxt)
                    self.assertEqual(r["replay"], complete)
                    self.assertEqual(len(srv.requests), 1 if complete else 2)
                    self.assertGreaterEqual(nxt.db.execute("SELECT debit FROM policy").fetchone()[0], debit)
                    self.assertEqual(
                        nxt.db.execute("SELECT attempts FROM resources").fetchone()[0], 1 if complete else 2
                    )

    def test_fstat_body_credit_write_and_fsync_faults_close_immediately(self):
        for seam in ["fstat", "credit", "write", "fsync"]:
            with self.subTest(seam=seam):
                srv, s, _ = self.setup_session()
                actual = getattr(os, seam, None)
                fired = []
                if seam == "credit":
                    actual_charge = s.charge

                    def operation(n):
                        if n == 5 and not fired:
                            fired.append(True)
                            raise sqlite3.OperationalError("R21 controlled credit fault before body")
                        return actual_charge(n)

                    hook = patch.object(s, "charge", operation)
                else:

                    def operation(fd, *a, _actual=actual):
                        if any(v[0] == fd for v in self.opened) and not fired:
                            fired.append(True)
                            raise OSError(5, "R21 controlled " + seam)
                        return _actual(fd, *a)

                    hook = patch.object(os, seam, operation)
                with self.track(), hook, self.assertRaises((OSError, sqlite3.OperationalError)):
                    self.fetch(s)
                self.closed()
                self.assertEqual(len(list(s.root.glob("input-*"))), 0)
                self.assertEqual(
                    s.db.execute("SELECT debit FROM policy").fetchone()[0],
                    16384 if seam in ["fstat", "credit"] else 16389,
                )
                self.assertEqual(self.fetch(s)["status"], "OBSERVED")
                self.assertEqual(len(srv.requests), 2)

    def test_credit_commit_before_after_conserves_durable_credit(self):
        for mode in ["commit-before", "commit-after"]:
            with self.subTest(mode=mode):
                srv, s, _ = self.setup_session()
                original = s.charge

                def charge(n):
                    if n == 5 and not isinstance(s.db, FaultDB):
                        s.db = FaultDB(s.db, "UPDATE policy SET debit=", mode)
                    return original(n)

                with (
                    self.track(),
                    patch.object(s, "charge", charge),
                    self.assertRaises(sqlite3.OperationalError),
                ):
                    self.fetch(s)
                self.closed()
                self.assertEqual(
                    s.db.execute("SELECT debit FROM policy").fetchone()[0],
                    16389 if mode.endswith("after") else 16384,
                )
                self.fetch(s)
                self.assertEqual(
                    s.db.execute("SELECT debit FROM policy").fetchone()[0],
                    32778 if mode.endswith("after") else 32773,
                )
                self.assertEqual(len(srv.requests), 2)

    def test_live_unknown_storage_does_not_guess_or_mask_original(self):
        srv, s, name = self.setup_session()
        s.db = FaultDB(s.db, "UPDATE resources SET inode=", "execute")
        with (
            self.track(),
            patch.object(s.db, "rollback", side_effect=sqlite3.OperationalError("unknown rollback")),
        ):
            with self.assertRaises(sqlite3.OperationalError) as raised:
                self.fetch(s)
        self.closed()
        self.assertIn("execute failure", str(raised.exception))
        self.assertTrue(any("UNKNOWN_RETAINED" in n for n in raised.exception.__notes__))
        self.assertEqual(len(list(s.root.glob("input-*"))), 1)
        with self.assertRaisesRegex(Refusal, "SESSION_STORAGE_OUTCOME_UNKNOWN"):
            self.fetch(s)
        s.close()
        self.closed()
        nxt = transport.Session(self.parent, name, 300000, 16, srv.origin, reopen=True)
        self.addCleanup(nxt.close)
        with self.assertRaisesRegex(Refusal, "STALE_OWNERSHIP_UNKNOWN"):
            self.fetch(nxt)
        self.assertEqual(len(srv.requests), 1)

    def test_persistent_fstat_and_foreign_replacement_remain_unknown(self):
        for mode in ["fstat", "foreign"]:
            with self.subTest(mode=mode):
                srv, s, _ = self.setup_session()
                original = os.fstat

                def fstat(fd):
                    if any(v[0] == fd for v in self.opened):
                        raise OSError(5, "cannot prove inode")
                    return original(fd)

                original_execute = s.db.execute

                class Replace:
                    def __getattr__(self, n):
                        return getattr(s.db_original, n)

                    def execute(self, sql, *a):
                        if sql.startswith("UPDATE resources SET inode="):
                            p = next(s.root.glob("input-*"))
                            p.rename(s.root / "own-moved")
                            p.write_bytes(b"foreign-sentinel")
                            raise sqlite3.OperationalError("original storage failure")
                        return original_execute(sql, *a)

                s.db_original = s.db
                if mode == "foreign":
                    s.db = Replace()
                hook = (
                    patch.object(os, "fstat", fstat)
                    if mode == "fstat"
                    else patch.object(s, "valid", wraps=s.valid)
                )
                with self.track(), hook, self.assertRaises((OSError, sqlite3.OperationalError)):
                    self.fetch(s)
                self.closed()
                if mode == "foreign":
                    self.assertEqual(next(s.root.glob("input-*")).read_bytes(), b"foreign-sentinel")
                with self.assertRaisesRegex(Refusal, "SESSION_STORAGE_OUTCOME_UNKNOWN"):
                    self.fetch(s)
                self.assertEqual(len(srv.requests), 1)

    def test_real_process_crash_before_binding_loses_in_memory_proof(self):
        srv = Server()
        self.addCleanup(srv.close)
        name = "fixture-" + uuid.uuid4().hex[:16]
        code = """import os,socket,sys
from pathlib import Path
from splime_research06.transport import Session,FixtureOrigin
listener=socket.socket(fileno=int(sys.argv[1]))
s=Session(Path(sys.argv[3]),sys.argv[4],300000,16,FixtureOrigin(listener,sys.argv[2],{'/good'}))
real=os.open
def opening(name,flags,*a,**kw):
 fd=real(name,flags,*a,**kw)
 if str(name).startswith('input-') and flags & os.O_EXCL:os._exit(73)
 return fd
os.open=opening
s.fetch('/good',4,10,None,'"v1"',prefix=True)
"""
        p = subprocess.run(
            [sys.executable, "-B", "-c", code, str(srv.sock.fileno()), srv.nonce, str(self.parent), name],
            pass_fds=(srv.sock.fileno(),),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 73, p.stderr.decode())
        s = transport.Session(self.parent, name, 300000, 16, srv.origin, reopen=True)
        self.addCleanup(s.close)
        self.assertEqual(s.db.execute("SELECT debit FROM policy").fetchone()[0], 16384)
        with self.assertRaisesRegex(Refusal, "STALE_OWNERSHIP_UNKNOWN"):
            self.fetch(s)
        self.assertEqual(len(srv.requests), 1)
        self.assertEqual(next(s.root.glob("input-*")).stat().st_size, 0)

    def test_close_cannot_release_owner_during_fetch(self):
        _, s, name = self.setup_session()
        calls = []

        def cancel():
            with self.assertRaisesRegex(Refusal, "SESSION_BUSY"):
                s.close()
            with self.assertRaises(BlockingIOError):
                transport.Session(self.parent, name, 300000, 16, s.origin, reopen=True)
            calls.append(True)
            return False

        self.assertEqual(self.fetch(s, cancel=cancel)["status"], "OBSERVED")
        self.assertTrue(calls)
        s.close()

    def test_unknown_close_holds_owner_preserves_cause_until_child_end(self):
        srv = Server()
        self.addCleanup(srv.close)
        name = "fixture-" + uuid.uuid4().hex[:16]
        code = """import os,socket,sys
from pathlib import Path
from splime_research06.transport import Session,FixtureOrigin
from splime_research06.core import Refusal
listener=socket.socket(fileno=int(sys.argv[1]))
parent=Path(sys.argv[3]);name=sys.argv[4];origin=FixtureOrigin(listener,sys.argv[2],{'/good'})
s=Session(parent,name,300000,16,origin)
opening,closing=os.open,os.close
inputs=[]
def op(name,flags,*a,**kw):
 fd=opening(name,flags,*a,**kw)
 if str(name).startswith('input-') and flags & os.O_EXCL:inputs.append(fd)
 return fd
def close(fd):
 if fd in inputs:raise OSError(5,'controlled unknown close')
 return closing(fd)
def write(fd,b):raise OSError(28,'original controlled write failure')
os.open,os.close,os.write=op,close,write
try:s.fetch('/good',4,10,None,'"v1"',prefix=True)
except OSError as e:
 assert e.errno==28 and any('close outcome unknown' in n for n in e.__notes__)
else:raise AssertionError('must refuse')
assert os.fstat(inputs[0]).st_nlink==1
try:s.close()
except Refusal as e:assert e.code=='INPUT_PHYSICAL_END_UNKNOWN'
else:raise AssertionError('released unknown physical input')
try:Session(parent,name,300000,16,origin,reopen=True)
except BlockingIOError:pass
else:raise AssertionError('second owner admitted')
print('PASS close unknown retained; original errno28; owner held; child exit closes own FD',flush=True)
os._exit(0)
"""
        p = subprocess.run(
            [sys.executable, "-B", "-c", code, str(srv.sock.fileno()), srv.nonce, str(self.parent), name],
            pass_fds=(srv.sock.fileno(),),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertIn(b"owner held", p.stdout)
        s = transport.Session(self.parent, name, 300000, 16, srv.origin, reopen=True)
        self.addCleanup(s.close)
        self.assertEqual(s.retained()["retained_input_bytes"], 0)
        self.assertEqual(s.db.execute("SELECT debit FROM policy").fetchone()[0], 16389)

    def test_socket_close_unknown_keeps_owner_until_real_child_end(self):
        srv = Server()
        self.addCleanup(srv.close)
        name = "fixture-" + uuid.uuid4().hex[:16]
        code = """import os,socket,sys
from pathlib import Path
from splime_research06.transport import Session,FixtureOrigin
from splime_research06.core import Refusal
listener=socket.socket(fileno=int(sys.argv[1]));parent=Path(sys.argv[3]);name=sys.argv[4]
origin=FixtureOrigin(listener,sys.argv[2],{'/good'});s=Session(parent,name,300000,16,origin)
actual=socket.socket;handles=[]
class Handle:
 def __init__(self,*a,**kw):self.raw=actual(*a,**kw);handles.append(self)
 def __getattr__(self,n):return getattr(self.raw,n)
 def close(self):raise OSError(5,'controlled socket close unknown')
socket.socket=Handle
try:s.fetch('/good',4,10,None,'"v1"',prefix=True)
except OSError as e:assert e.errno==5 and any('UNKNOWN_RETAINED' in n for n in e.__notes__)
else:raise AssertionError('must refuse')
assert handles[0].raw.fileno()>=0
try:s.close()
except Refusal as e:assert e.code=='INPUT_PHYSICAL_END_UNKNOWN'
else:raise AssertionError('owner released')
try:Session(parent,name,300000,16,origin,reopen=True)
except BlockingIOError:pass
else:raise AssertionError('second owner')
print('PASS unknown socket end holds owner; child exit proves end',flush=True)
os._exit(0)
"""
        p = subprocess.run(
            [sys.executable, "-B", "-c", code, str(srv.sock.fileno()), srv.nonce, str(self.parent), name],
            pass_fds=(srv.sock.fileno(),),
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertIn(b"holds owner", p.stdout)
        s = transport.Session(self.parent, name, 300000, 16, srv.origin, reopen=True)
        self.addCleanup(s.close)
        self.assertTrue(self.fetch(s)["replay"])
        self.assertEqual(len(srv.requests), 1)
        self.assertEqual(s.db.execute("SELECT debit FROM policy").fetchone()[0], 16389)
