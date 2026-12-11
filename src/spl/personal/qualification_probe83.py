"""New immutable fixed Core revision; historical81 source remains unchanged."""

import hashlib

try:
    from .qualification_probe81 import BODY as OLD_BODY, INPUT_SCHEMA, OUTPUT_SCHEMA
except ImportError:  # pinned guest watchdog input, not an installed package
    from qualification_probe81 import BODY as OLD_BODY, INPUT_SCHEMA, OUTPUT_SCHEMA

HANG = """if mode == 'hang':
    signal.signal(signal.SIGTERM,signal.SIG_IGN)
    read_fd,write_fd=os.pipe()
    child=os.fork()
    if child==0:
        os.close(read_fd)
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        os.write(write_fd,b'R');os.close(write_fd)
        while True:time.sleep(1)
    os.close(write_fd)
    try:
        if os.read(read_fd,1)!=b'R':raise RuntimeError('child_not_ready83')
    finally:os.close(read_fd)
    marker={'kind':'FIXED_HANG_CORE_AND_IGNORING_CHILD83','core_pid':os.getpid(),'child_pid':child,'core_start':Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19],'child_start':Path('/proc/'+str(child)+'/stat').read_text().rsplit(')',1)[1].split()[19],'pid_namespace':os.stat('/proc/self/ns/pid').st_ino}
    with open('/tmp/splime-core-ready83.next','x')as f:json.dump(marker,f);f.flush();os.fsync(f.fileno())
    os.replace('/tmp/splime-core-ready83.next','/tmp/splime-core-ready83.json')
    while True:time.sleep(1)
"""
BODY = OLD_BODY[: OLD_BODY.index("if mode == 'hang':")] + HANG + "raise RuntimeError('fixed_probe_mode')\n"
YAML = (
    "- !DFunction\n  name: qualify81\n  inputs: [{name: mode, type: str}]\n  outputs: [{name: default, type: dict}]\n  body: |\n"
    + "".join("    " + line + "\n" for line in BODY.splitlines())
)
SOURCE_SHA256 = hashlib.sha256(YAML.encode()).hexdigest()
