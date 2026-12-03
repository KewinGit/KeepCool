"""A program that plays ssh in the tests: it never connects anywhere.

Given as the "ssh" of the remote settings (through a small wrapper that the test writes, see test_remote.py), it records its
arguments in calls.jsonl of the folder named by FAKE_SSH_DIR, and then does what state.json of that folder says:

- mode "ok": a command (the last argument, as ssh passes the command line to the other machine) is run on this machine with the
  home folder, and the PATH, that state.json names, as if it ran on the other one. With -N and -L it plays the tunnel: it
  listens on the local port and forwards every connection to the port on 127.0.0.1, until it is killed. A local port that is
  taken ends it with 255, as ExitOnForwardFailure does.
- mode "password": what ssh says when BatchMode is on and a key is not accepted; ends with 255.
- mode "hang": says nothing and does not end.
"""

import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

folder = Path(os.environ["FAKE_SSH_DIR"])
state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
arguments = sys.argv[1:]
with open(folder / "calls.jsonl", "a", encoding="utf-8") as calls:
    calls.write(json.dumps(arguments) + "\n")
if state.get("mode") == "hang":
    time.sleep(600)
if state.get("mode") == "password":
    sys.stderr.write("gpu-box: Permission denied (publickey,password).\n")
    sys.exit(255)


def pump(source: socket.socket, target: socket.socket) -> None:
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            target.sendall(data)
    except OSError:
        pass
    try:
        target.shutdown(socket.SHUT_WR)  # this side is done; the other may still be answering
    except OSError:
        pass


def forward(client: socket.socket, onward: socket.socket) -> None:
    threads = [threading.Thread(target=pump, args=(client, onward), daemon=True), threading.Thread(target=pump, args=(onward, client), daemon=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    client.close()
    onward.close()


if "-N" in arguments:
    _, local, _, remote = arguments[arguments.index("-L") + 1].split(":")
    listener = socket.socket()
    if os.name != "nt":  # as ssh does: the port of a tunnel that ended a moment ago can be taken again. On Windows the option would let two programs share it
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("127.0.0.1", int(local)))
    except OSError as error:
        sys.stderr.write(f"bind [127.0.0.1]:{local}: {error}\nchannel_setup_fwd_listener_tcpip: cannot listen to port: {local}\n")
        sys.exit(255)
    listener.listen(16)
    while True:
        client, _ = listener.accept()
        try:
            onward = socket.create_connection(("127.0.0.1", int(remote)), timeout=5)
        except OSError:
            client.close()
            continue
        threading.Thread(target=forward, args=(client, onward), daemon=True).start()

environment = {**os.environ, "HOME": state["home"], "USERPROFILE": state["home"], "PATH": state["path"]}
done = subprocess.run(shlex.split(arguments[-1]), env=environment, stdin=sys.stdin, check=False)
sys.exit(done.returncode)
