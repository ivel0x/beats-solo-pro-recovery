"""Interactive, offline usability exercise. There is no physical device path."""
import argparse
import gc
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import solo_pro as app
from test_python import example, shared_cases


def main():
    import tkinter as tk
    from tkinter import messagebox

    cases = shared_cases()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=cases, default="original", nargs="?")
    name = parser.parse_args().case
    session, confirm = app.Session, app.confirm_once
    active = None

    def device():
        nonlocal active
        active = example(name, cases[name])
        return nullcontext((active, active.check_same))

    def consent(root, closed, original):
        if confirm(root, closed, original):
            return active.confirm((active.current, active.pending), closed_hinge=closed)
        return False

    class DemoReport(app.Report):
        def __init__(self, mode):
            super().__init__(mode)
            self.lines.append("SIMULATION ONLY. No headphones were connected to this test.")

    with tempfile.TemporaryDirectory() as folder, \
            patch.object(app, "usb_device", device), \
            patch.object(app, "Session", lambda d, same, log, *unused: session(d, same, log, d)), \
            patch.object(app, "confirm_once", consent), \
            patch.object(app, "Report", DemoReport), \
            patch.object(app, "reports_folder", return_value=Path(folder)):
        # Keep history across simulated relaunches, separate from real reports.
        root = tk.Tk()

        def launch():
            ui = app.RecoveryWindow(root)
            root.title(f"SIMULATION ONLY — {name} — Solo Pro Recovery")

            def close():
                if ui.busy:
                    ui.close()
                elif messagebox.askyesno("Offline simulation", "Reopen with these simulated reports? "
                                         "Choose No to finish and remove them.", parent=root):
                    root.after_cancel(ui.timer)
                    for child in root.winfo_children():
                        child.destroy()
                    root.after_idle(launch)
                else:
                    ui.close()

            root.protocol("WM_DELETE_WINDOW", close)
            if root.tk.call("tk", "windowingsystem") == "aqua":
                root.createcommand("::tk::mac::Quit", close)

        launch()
        root.mainloop()
        # Release any Tk reference cycles on the main thread.
        del root
        gc.collect()


if __name__ == "__main__":
    main()
