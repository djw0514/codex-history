"""Run with python -I -B . from the project directory."""

import sys


def main():
    if sys.argv[1:] == ["--self-test"]:
        # Verify the packaged Tcl/Tk and SQLite libraries without opening any user data.
        import sqlite3
        from contextlib import closing
        from codex_history import ui

        root = ui.tk.Tk()
        root.withdraw()
        try:
            with closing(sqlite3.connect(":memory:")) as db:
                db.execute("SELECT 1").fetchone()
            root.update()
        finally:
            root.destroy()
        return 0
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
