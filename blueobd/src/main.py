#!/usr/bin/env python3
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw

from ui.window import BlueOBDWindow


class BlueOBDApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="io.github.ProfessionalOutsider.BlueOBD")

    def do_activate(self):
        win = BlueOBDWindow(self)
        win.present()


if __name__ == "__main__":
    app = BlueOBDApp()
    app.run()
