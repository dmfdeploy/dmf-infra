#!/usr/bin/python
# WANT_JSON
"""Stand-in for kubernetes.core.k8s_info in tests.

It reads one Service. The test gives the Service in `fixture_service`. The
stand-in returns it only when `kind`, `name` and `namespace` match, and
returns no resources otherwise, as the real module does for a Service that
doesn't exist. It never reaches a cluster. When `calls_file` is set, each call
appends one line there, so a test can tell whether the read was made. Any
other option fails the task, because this stand-in does not model it.
"""
import json
import sys

KNOWN = {"kubeconfig", "api_version", "kind", "name", "namespace",
         "fixture_service", "calls_file"}


def main():
    with open(sys.argv[1], encoding="utf-8") as handle:
        args = json.load(handle)
    unknown = sorted(k for k in set(args) - KNOWN if not k.startswith("_ansible_"))
    if unknown:
        print(json.dumps({
            "failed": True,
            "msg": "the stand-in k8s_info does not model these options: "
                   + ", ".join(unknown),
        }))
        return
    if args.get("calls_file"):
        with open(args["calls_file"], "a", encoding="utf-8") as calls:
            calls.write(f"{args.get('kind')} {args.get('namespace')}/{args.get('name')}\n")
    service = args.get("fixture_service") or {}
    meta = service.get("metadata", {})
    found = (args.get("kind") == "Service"
             and args.get("name") == meta.get("name")
             and args.get("namespace") == meta.get("namespace"))
    print(json.dumps({"changed": False, "resources": [service] if found else []}))


if __name__ == "__main__":
    main()
