"""Isolated live production process. No mocked LLM or rendering calls."""
import argparse
import os
from pathlib import Path
from types import MappingProxyType

from qualification.spec import EMPTY, load_suite, production_args

CRASH_EXIT = 75


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument("--managed", action="store_true")
    parser.add_argument("--remote-override")
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--crash-after", type=int)
    args = parser.parse_args(argv)
    case = load_suite()[args.case]
    import minimax as engine

    # Set only configuration in this private process. Do not overwrite the
    # user's authoring files or change production parsing/stage behavior.
    engine.CANONICAL_DATA_FILE = str(EMPTY)
    engine.PHRASE_EXCLUSIONS_FILE = str(EMPTY)
    engine.SUBJECT_DEFINITIONS_FILE = str(EMPTY)
    engine.LLM_PURPOSE_PROFILES = MappingProxyType({
        purpose: MappingProxyType({**profile, "seed": case["llm_seed"]})
        for purpose, profile in engine.LLM_PURPOSE_PROFILES.items()
    })
    engine.EXTRACTOR_LLM_SETTINGS = MappingProxyType({
        **engine.EXTRACTOR_LLM_SETTINGS, "seed": case["llm_seed"]
    })
    config = {**engine.SETTINGS.get("ai_runtime", {}), "enabled": args.managed}
    if args.remote_override:
        if not args.managed or config.get("provider", "remote") != "remote":
            parser.error("Remote fault injection requires managed remote mode")
        config["remote_url"] = args.remote_override
    engine.SETTINGS["ai_runtime"] = config

    if args.crash_after is not None:
        if args.resume or not 1 <= args.crash_after < case["count"]:
            parser.error("Crash requires a fresh run and an intermediate segment")
        from rendering import sequence
        original = sequence.run

        def crash_at_durable_boundary(*positional, **keywords):
            state = original(*positional, **keywords)
            if len(state["results"]) >= args.crash_after and state["pending"] is None:
                # Actual abrupt process loss after G4's durable commit, before
                # jobs.json publication. No exception unwinding or GPU job kill.
                print("QUALIFICATION: intentional process loss after durable G4 commit", flush=True)
                os._exit(CRASH_EXIT)
            return state

        sequence.run = crash_at_durable_boundary

    cli = ["--run", str(args.resume.resolve())] if args.resume else production_args(case, args.runs)
    engine.main(cli)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit(130) from None
