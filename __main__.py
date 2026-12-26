"""Run with python -I -B . from the project directory."""

import sys


def main():
    if sys.argv[1:] == ["--self-test"]:
        # Verify the packaged Tcl/Tk and SQLite libraries without opening any user data.
        import sqlite3
        from pathlib import Path
        import tempfile
        from uuid import uuid4
        from contextlib import closing
        from codex_history import ui

        root = ui.tk.Tk()
        root.withdraw()
        try:
            with closing(sqlite3.connect(":memory:")) as db:
                db.execute("SELECT 1").fetchone()
            empty = Path(tempfile.gettempdir()) / f"history-self-test-{uuid4()}"
            window = ui.Browser(root, ui.Registry(empty, empty / "default"))
            if window.data or window.registry.current.managed:
                raise RuntimeError("Unexpected data in isolated self-test")
            if getattr(sys, "frozen", False):
                import ctypes
                import ssl
                import lmfpd
                from PIL import Image, ImageTk
                if not ctypes.sizeof(ctypes.c_void_p) or not ssl.OPENSSL_VERSION:
                    raise RuntimeError("Native runtime unavailable")
                if len(lmfpd.generate_challenges(3)) != 3:
                    raise RuntimeError("Dubias sampling unavailable")
                thumbnail = ImageTk.PhotoImage(Image.new("RGB", (2, 2)), master=root)
                if thumbnail.width() != 2:
                    raise RuntimeError("Image preview unavailable")
            root.update()
        finally:
            root.destroy()
        return 0
    if sys.argv[1:] == ["--help"]:
        print("Codex History | python -I -B .")
        return 0
    if len(sys.argv) == 3 and sys.argv[1] == "--new":
        from codex_history.terminal import continue_in_terminal

        return continue_in_terminal(None, sys.argv[2])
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
