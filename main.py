"""HR Auto Punch - entry point.  Run:  python main.py   (add --background to start hidden in the tray)."""
import os
import sys
import traceback


def _crash(text: str) -> None:
    try:
        from autopunch import paths

        with open(os.path.join(paths.data_dir(), "crash.log"), "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, text[-900:], "HR Auto Punch - error", 0x10)
        except Exception:
            pass
    else:
        print(text, file=sys.stderr)


def main() -> int:
    background = "--background" in sys.argv
    try:
        from autopunch import single

        holder = {}

        def show():
            app = holder.get("app")
            if app is not None:
                app.post(app.show_window)

        if not single.acquire(show):
            return 0  # another copy is running and was asked to show its window
        from autopunch.ui import App

        app = App(background)
        holder["app"] = app
        app.run()
    except Exception:
        _crash("HR Auto Punch crashed:\n" + traceback.format_exc())
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
