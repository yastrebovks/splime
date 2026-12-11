#!/usr/bin/env python3
from cluster_support import Services


def increment(value: int) -> int:
    return value + 1


def check():
    with Services() as services:
        services.central()
        author = services.connected("author")
        worker = services.connected("worker")
        author.publish(increment, name="r1_increment")
        assert (
            worker.call(
                "r1_increment", target_machine="worker", kwargs={"value": 41}, timeout_seconds=30, progress=False
            ).output
            == 42
        )


if __name__ == "__main__":
    # Existing public Services helper only starts actual CLI/HTTP services.
    try:
        check()
    except (AssertionError, OSError, RuntimeError) as exc:
        print("GP9 FAIL: " + str(exc)[:900])
        raise SystemExit(1) from None
    print("GP9 PASS: SDK publish and remote call through local server")
