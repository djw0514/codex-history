"""Run with python -I -B . from the project directory."""

import sys


def main():
    if sys.argv[1:] == ["--help"]:
        print("Codex History | python -I -B .")
        return 0
    if len(sys.argv) == 4 and sys.argv[1] == "--continue":
        from codex_history.terminal import continue_in_terminal

        return continue_in_terminal(sys.argv[2], sys.argv[3])
    if len(sys.argv) != 1:
        raise SystemExit("Usage: python -I -B .")
    from codex_history.ui import run

    run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
