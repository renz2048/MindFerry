"""Entry point for the self-contained desktop sidecar."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    from mindferry.transfer import main
    main()
