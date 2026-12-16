#!/usr/bin/env python3
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw

from ui.window import ZenOBDWindow


class ZenOBDApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="org.zenobd.ZenOBD")

    def do_activate(self):
        win = ZenOBDWindow(self)
        win.present()


if __name__ == "__main__":
    app = ZenOBDApp()
    app.run()
