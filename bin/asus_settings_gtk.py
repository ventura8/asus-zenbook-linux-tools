"""One place that pins the GTK 4 and libadwaita versions before loading them."""

from importlib import import_module

import gi

gi.require_versions({"Gtk": "4.0", "Adw": "1", "Gdk": "4.0", "Gsk": "4.0", "Graphene": "1.0"})

Adw = import_module("gi.repository.Adw")
Gdk = import_module("gi.repository.Gdk")
Gio = import_module("gi.repository.Gio")
GLib = import_module("gi.repository.GLib")
Graphene = import_module("gi.repository.Graphene")
Gsk = import_module("gi.repository.Gsk")
Gtk = import_module("gi.repository.Gtk")
Pango = import_module("gi.repository.Pango")
