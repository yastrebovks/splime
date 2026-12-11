"""Small public CLI; service execution stays in its existing owners."""

import argparse
import json
import sys


def main():
    parser = argparse.ArgumentParser(prog="spl")
    commands = parser.add_subparsers(dest="command", required=True)
    hardware_parser = commands.add_parser("hardware", help="Read this computer’s hardware as JSON")
    hardware_parser.add_argument("--home", help="Refresh the running Personal home through its owner")
    hardware_parser.add_argument("--rescan", action="store_true", help="Refresh GPU and software facts")
    agent = commands.add_parser("agent", help="Run approved owner Agents")
    ac = agent.add_subparsers(dest="agent_command", required=True)
    run = ac.add_parser("run")
    run.add_argument("name")
    run.add_argument("prompt")
    run.add_argument("--home", required=True)
    models = commands.add_parser("models", help="Qualify local models on this computer")
    mc = models.add_subparsers(dest="models_command", required=True)
    qualify = mc.add_parser("qualify")
    qualify.add_argument("profile")
    qualify.add_argument("--home", required=True)
    cuda = mc.add_parser("cuda-runtime", help="Review or explicitly download the official llama+cudart pair")
    cuda.add_argument("--home", required=True)
    choice = cuda.add_mutually_exclusive_group()
    choice.add_argument("--download", action="store_true")
    choice.add_argument("--cancel", action="store_true")
    cuda.add_argument("--consent", action="store_true")
    cuda.add_argument("--digest")
    backend = mc.add_parser("backend", help="Explicit backend for the next model load")
    backend.add_argument("backend", choices=["auto", "CUDA", "Vulkan", "user-CUDA", "CPU"])
    backend.add_argument("--home", required=True)
    args = parser.parse_args()
    if args.command == "models":
        from .model_client import ModelClient

        try:
            client = ModelClient(args.home)
            if args.models_command == "cuda-runtime":
                offer = client.cuda_runtime()
                runtime = offer["offer"]["runtime"]
                if runtime:
                    print(
                        "Official CUDA "
                        + runtime["cuda_version"]
                        + ": "
                        + str(runtime["bytes"])
                        + " bytes total ("
                        + ", ".join(f["name"] + ": " + str(f["bytes"]) + " bytes" for f in runtime["artifacts"])
                        + ").",
                        file=sys.stderr,
                    )
                if args.download:
                    if not args.consent or not args.digest:
                        raise ValueError(
                            "Use --download --consent --digest after reviewing both archives and the exact bytes above."
                        )
                    result = client.cuda_runtime(consent=True, runtime_digest=args.digest)
                else:
                    result = client.cuda_runtime(cancel=True) if args.cancel else offer
            elif args.models_command == "backend":
                result = client.select_backend(args.backend)
            else:
                result = client.qualify(args.profile)
        except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
            print("spl models " + args.models_command + ": " + str(exc), file=sys.stderr)
            raise SystemExit(2) from None
        print(json.dumps(result, indent=2))
        if args.models_command == "qualify" and (result["state"] != "succeeded" or not result["end_confirmed"]):
            raise SystemExit(1)
        return
    if args.command == "agent":
        from .agent_client import AgentClient

        print(json.dumps(AgentClient(args.home).run(args.name, args.prompt)))
        return
    if args.command == "hardware":
        from .hardware import hardware

        try:
            if args.home:
                from spl import SPLClient

                result = SPLClient(personal_home=args.home).hardware(rescan=args.rescan)
            else:
                result = hardware(rescan=args.rescan)
            print(json.dumps(result, indent=2))
        except (OSError, ValueError, RuntimeError) as error:
            print("Hardware scan unavailable: " + str(error), file=sys.stderr)
            raise SystemExit(2) from None


if __name__ == "__main__":
    main()
