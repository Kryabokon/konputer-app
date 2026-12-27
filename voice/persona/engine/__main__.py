"""python3 -m engine direct|measure [--config FILE]: JSON on stdin, JSON on stdout.

Always exits 0. Some hosts read a non-zero exit from a hook as "stop", and this must never stop a reply.
"""
import json
import sys

from . import calls, config

USAGE = "usage: python3 -m engine direct|measure [--config FILE] < input.json"


def main(args):
    call = {"direct": calls.direct, "measure": calls.measure}.get(args[0] if args else None)
    rest = args[1:]
    if call is None or not (rest == [] or (len(rest) == 2 and rest[0] == "--config")):
        return {"problems": [USAGE]}
    try:
        settings = config.load(rest[1]) if rest else config.Config()
        data = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (OSError, ValueError) as err:
        # An empty result in the call's own shape, plus the reason.
        result = call({}, config.Config(enabled=False))
        result["problems"] = [f"{type(err).__name__}: {err}"]
        return result
    return call(data, settings)


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:])))
