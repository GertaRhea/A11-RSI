"""Trusted worker for the v09 Linux qualification command."""

import json
import os
import runpy

from a11v09.core import ConfigError, IntegrityError, read
from a11v09.data import predict, train_model


def main():
    request = read("/request.json")
    operation = request["operation"]
    if operation == "output_limit_probe":
        # Fixed synthetic payload. Exceeds the worker's 64 KiB stdout file limit.
        os.write(1, b"x" * 65536)
        os.write(1, b"x")
        return
    artifacts = {}
    if operation == "manual":
        namespace = runpy.run_path("/extension.py")
        try:
            result = namespace[request["entry"]](request["payload"])
        except Exception:
            print('{"candidate_error":true}', flush=True)
            raise SystemExit(5) from None
    elif operation in ("hook", "tool"):
        entry = {"hook": "handle", "tool": "run"}[operation]
        namespace = runpy.run_path("/extension.py")
        result = namespace[entry](request["payload"])
    elif operation == "train":
        view = request["view"]
        model = train_model(view["train"], view["label"], view["classes"], "text_nb")
        artifacts["model.json"] = model
        result = predict(model, view["test"])
    elif operation == "reload":
        model = read("/model.json")
        if model["kind"] != "nb" or set(model) != {"kind", "classes", "counts", "vocab"}:
            raise IntegrityError("Unexpected trusted model format")
        result = predict(model, request["test"])
    else:
        raise ConfigError("Unsupported qualification operation")
    artifacts["result.json"] = result
    print(json.dumps(artifacts, ensure_ascii=False, separators=(",", ":"), allow_nan=False))


if __name__ == "__main__":
    main()
