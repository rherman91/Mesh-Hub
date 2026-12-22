"""Launch Mesh Hub in its portable workspace."""

import argparse
import sys
import tkinter as tk
from importlib.resources import files
from pathlib import Path
from tkinter import messagebox

from .app import App
from .domain import MeshError
from .storage import WorkspaceLock
from .ui_parts import BG, theme


def main():
    parser = argparse.ArgumentParser(description="Mesh Hub")
    parser.add_argument("--data-dir", type=Path, default=Path.cwd() / "data")
    parser.add_argument("--smoke-test", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = tk.Tk()
    root.title("Mesh Hub · Mesh radio configuration")
    root.configure(bg=BG)
    root.geometry("1190x815")
    root.minsize(910, 675)
    icon = files("meshhub").joinpath("mesh-hub.png")
    if icon.is_file():
        root.iconphoto(True, tk.PhotoImage(file=str(icon)))
    theme(root)
    root.update_idletasks()
    lock = None
    try:
        lock = WorkspaceLock(args.data_dir / ".workspace.lock")
        app = App(root, args.data_dir)
        if args.smoke_test:
            from .meshtastic_adapter import DEMO
            from .domain import Endpoint
            adapter = app.adapters["meshtastic"]
            endpoint = Endpoint(DEMO)
            app.snapshot = adapter.read(endpoint)
            app.endpoint = endpoint
            app.choose_profile(app.starters[0])
            app.visit("Radio setup")
            plan = adapter.preview(app.snapshot, {"lora.hop_limit": 4}, False)
            result = adapter.apply(endpoint, plan, lambda _text: None)
            if result.status != "Verified":
                raise MeshError("Demo smoke test failed.")
            args.smoke_test.write_text("Mesh Hub UI initialized and demo read-back verified.\n", encoding="utf-8")
            root.after(150, root.destroy)
        root.mainloop()
    except (OSError, MeshError) as exc:
        root.withdraw()
        messagebox.showerror("Mesh Hub could not open", str(exc), parent=root)
        root.destroy()
        return 1
    finally:
        if lock is not None:
            lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
