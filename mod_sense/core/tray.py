"""Pure PyGObject/Gio D-Bus StatusNotifierItem (System Tray) + XDG Autostart helper."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

SNI_XML = """
<node>
  <interface name="org.kde.StatusNotifierItem">
    <method name="Activate">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="SecondaryActivate">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="ContextMenu">
      <arg type="i" name="x" direction="in"/>
      <arg type="i" name="y" direction="in"/>
    </method>
    <method name="Scroll">
      <arg type="i" name="delta" direction="in"/>
      <arg type="s" name="orientation" direction="in"/>
    </method>
    <property name="Category" type="s" access="read"/>
    <property name="Id" type="s" access="read"/>
    <property name="Title" type="s" access="read"/>
    <property name="Status" type="s" access="read"/>
    <property name="IconName" type="s" access="read"/>
    <property name="IconThemePath" type="s" access="read"/>
    <property name="Menu" type="o" access="read"/>
    <property name="ItemIsMenu" type="b" access="read"/>
    <property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
    <signal name="NewTitle"/>
    <signal name="NewIcon"/>
    <signal name="NewStatus"><arg type="s" name="status"/></signal>
    <signal name="NewToolTip"/>
  </interface>
</node>
"""

DBUSMENU_XML = """
<node>
  <interface name="com.canonical.dbusmenu">
    <method name="GetLayout">
      <arg type="i" name="parentId" direction="in"/>
      <arg type="i" name="recursionDepth" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="u" name="revision" direction="out"/>
      <arg type="(ia{sv}av)" name="layout" direction="out"/>
    </method>
    <method name="GetGroupProperties">
      <arg type="ai" name="ids" direction="in"/>
      <arg type="as" name="propertyNames" direction="in"/>
      <arg type="a(ia{sv})" name="properties" direction="out"/>
    </method>
    <method name="GetProperty">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="name" direction="in"/>
      <arg type="v" name="value" direction="out"/>
    </method>
    <method name="Event">
      <arg type="i" name="id" direction="in"/>
      <arg type="s" name="eventId" direction="in"/>
      <arg type="v" name="data" direction="in"/>
      <arg type="u" name="timestamp" direction="in"/>
    </method>
    <method name="AboutToShow">
      <arg type="i" name="id" direction="in"/>
      <arg type="b" name="needUpdate" direction="out"/>
    </method>
    <signal name="ItemsPropertiesUpdated">
      <arg type="a(ia{sv})" name="updatedProps"/>
      <arg type="a(ias)" name="removedProps"/>
    </signal>
    <signal name="LayoutUpdated">
      <arg type="u" name="revision"/>
      <arg type="i" name="parent"/>
    </signal>
    <property name="Version" type="u" access="read"/>
    <property name="Status" type="s" access="read"/>
  </interface>
</node>
"""

AUTOSTART_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart"
AUTOSTART_FILE = AUTOSTART_DIR / "mod-sense.desktop"


def is_autostart_enabled() -> bool:
    return AUTOSTART_FILE.exists()


def set_autostart_enabled(enabled: bool) -> tuple[bool, str]:
    try:
        if enabled:
            AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
            bin_cmd = "mod-sense"
            local_bin = Path.home() / ".local/bin/mod-sense"
            sys_bin = Path("/usr/bin/mod-sense")
            if local_bin.exists():
                bin_cmd = str(local_bin)
            elif sys_bin.exists():
                bin_cmd = str(sys_bin)
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=Mod Sense\n"
                "Comment=Monitoramento gamer, curva segura de fans e mods\n"
                f"Exec={bin_cmd} --minimized\n"
                "Icon=mod-sense\n"
                "Terminal=false\n"
                "X-GNOME-Autostart-enabled=true\n"
            )
            AUTOSTART_FILE.write_text(content, encoding="utf-8")
            return True, "Autostart ativado (iniciará minimizado na bandeja)."
        if AUTOSTART_FILE.exists():
            AUTOSTART_FILE.unlink()
        return True, "Autostart desativado."
    except OSError as exc:
        return False, str(exc)


class SystemTrayIcon:
    """Zero-dependency StatusNotifierItem tray icon for KDE/GNOME/XFCE."""

    SNI_PATH = "/StatusNotifierItem"
    MENU_PATH = "/MenuBar"

    def __init__(
        self,
        on_show: Callable[[], None],
        on_set_mode: Callable[[str], None],
        on_quit: Callable[[], None],
        icon_theme_path: str = "",
        active_mode: str = "balanced",
        autostart_enabled: bool = False,
        on_toggle_autostart: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self._on_show = on_show
        self._on_set_mode = on_set_mode
        self._on_quit = on_quit
        self._icon_theme_path = icon_theme_path
        self._active_mode = active_mode if active_mode in ("eco", "balanced", "performance") else "balanced"
        self._autostart_enabled = bool(autostart_enabled)
        self._on_toggle_autostart = on_toggle_autostart
        self._menu_revision = 1
        self._tooltip = "Mod Sense"
        self._bus: Optional[Gio.DBusConnection] = None
        self._sni_reg_id = 0
        self._menu_reg_id = 0
        self._name_id = 0
        self._bus_name = f"org.kde.StatusNotifierItem-{os.getpid()}-1"

    def start(self) -> bool:
        try:
            self._bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            sni_info = Gio.DBusNodeInfo.new_for_xml(SNI_XML)
            menu_info = Gio.DBusNodeInfo.new_for_xml(DBUSMENU_XML)

            self._sni_reg_id = self._bus.register_object(
                self.SNI_PATH,
                sni_info.interfaces[0],
                self._on_sni_call,
                self._on_sni_get_prop,
                None,
            )
            self._menu_reg_id = self._bus.register_object(
                self.MENU_PATH,
                menu_info.interfaces[0],
                self._on_menu_call,
                self._on_menu_get_prop,
                None,
            )
            self._name_id = Gio.bus_own_name_on_connection(
                self._bus,
                self._bus_name,
                Gio.BusNameOwnerFlags.NONE,
                self._on_name_acquired,
                None,
            )
            return True
        except Exception:
            return False

    def _on_name_acquired(self, conn: Gio.DBusConnection, name: str) -> None:
        try:
            conn.call(
                "org.kde.StatusNotifierWatcher",
                "/StatusNotifierWatcher",
                "org.kde.StatusNotifierWatcher",
                "RegisterStatusNotifierItem",
                GLib.Variant("(s)", (name,)),
                None,
                Gio.DBusCallFlags.NONE,
                -1,
                None,
                None,
            )
        except Exception:
            pass

    def update_tooltip(self, text: str) -> None:
        self._tooltip = text
        if self._bus and self._sni_reg_id:
            try:
                self._bus.emit_signal(
                    None,
                    self.SNI_PATH,
                    "org.kde.StatusNotifierItem",
                    "NewToolTip",
                    None,
                )
            except Exception:
                pass

    def stop(self) -> None:
        if self._bus:
            if self._sni_reg_id:
                self._bus.unregister_object(self._sni_reg_id)
                self._sni_reg_id = 0
            if self._menu_reg_id:
                self._bus.unregister_object(self._menu_reg_id)
                self._menu_reg_id = 0
        if self._name_id:
            Gio.bus_unown_name(self._name_id)
            self._name_id = 0

    def _on_sni_call(self, _conn, _sender, _path, _iface, method, _params, inv) -> None:
        if method in ("Activate", "SecondaryActivate"):
            GLib.idle_add(lambda: (self._on_show(), False)[-1])
        inv.return_value(None)

    def _on_sni_get_prop(self, _conn, _sender, _path, _iface, prop_name: str) -> Optional[GLib.Variant]:
        if prop_name == "Category":
            return GLib.Variant("s", "Hardware")
        if prop_name == "Id":
            return GLib.Variant("s", "mod-sense")
        if prop_name == "Title":
            return GLib.Variant("s", "Mod Sense")
        if prop_name == "Status":
            return GLib.Variant("s", "Active")
        if prop_name == "IconName":
            return GLib.Variant("s", "mod-sense")
        if prop_name == "IconThemePath":
            return GLib.Variant("s", self._icon_theme_path)
        if prop_name == "Menu":
            return GLib.Variant("o", self.MENU_PATH)
        if prop_name == "ItemIsMenu":
            return GLib.Variant("b", False)
        if prop_name == "ToolTip":
            return GLib.Variant("(sa(iiay)ss)", ("mod-sense", [], "Mod Sense", self._tooltip))
        return None

    def set_autostart_state(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._autostart_enabled:
            return
        self._autostart_enabled = enabled
        self._emit_menu_update()

    def set_active_mode(self, mode_key: str) -> None:
        if mode_key not in ("eco", "balanced", "performance") or mode_key == self._active_mode:
            return
        self._active_mode = mode_key
        self._emit_menu_update()

    def _emit_menu_update(self) -> None:
        self._menu_revision += 1
        if self._bus and self._menu_reg_id:
            try:
                updated = []
                for item in self._menu_items():
                    mid = item[0]
                    if item[2] not in (None, "__sep__"):
                        updated.append((mid, self._build_item_props(item)))
                self._bus.emit_signal(
                    None,
                    self.MENU_PATH,
                    "com.canonical.dbusmenu",
                    "ItemsPropertiesUpdated",
                    GLib.Variant("(a(ia{sv})a(ias))", (updated, [])),
                )
                self._bus.emit_signal(
                    None,
                    self.MENU_PATH,
                    "com.canonical.dbusmenu",
                    "LayoutUpdated",
                    GLib.Variant("(ui)", (self._menu_revision, 0)),
                )
            except Exception:
                pass

    def _menu_items(self) -> list[tuple[int, str, Optional[str]]]:
        return [
            (1, "Abrir Mod Sense", None),
            (10, "", "__sep__"),
            (2, "Modo: Econômico", "eco"),
            (3, "Modo: Balanceado", "balanced"),
            (4, "Modo: Performance", "performance"),
            (11, "", "__sep__"),
            (6, "Iniciar com o sistema", "__autostart__"),
            (5, "Sair completamente", None),
        ]

    def _build_item_props(self, item: tuple[int, str, Optional[str]]) -> dict[str, GLib.Variant]:
        _mid, label, mode_key = item
        if mode_key == "__sep__":
            return {
                "type": GLib.Variant("s", "separator"),
                "visible": GLib.Variant("b", True),
                "enabled": GLib.Variant("b", True),
            }
        props: dict[str, GLib.Variant] = {
            "label": GLib.Variant("s", label),
            "enabled": GLib.Variant("b", True),
            "visible": GLib.Variant("b", True),
        }
        if mode_key == "__autostart__":
            props["toggle-type"] = GLib.Variant("s", "checkmark")
            props["toggle-state"] = GLib.Variant("i", 1 if self._autostart_enabled else 0)
        elif mode_key is not None:
            checked = 1 if self._active_mode == mode_key else 0
            props["toggle-type"] = GLib.Variant("s", "checkmark")
            props["toggle-state"] = GLib.Variant("i", checked)
        return props

    def _on_menu_call(self, _conn, _sender, _path, _iface, method, params, inv) -> None:
        items = self._menu_items()
        item_map = {item[0]: item for item in items}
        if method == "GetLayout":
            children = []
            for item in items:
                props = self._build_item_props(item)
                children.append(GLib.Variant("(ia{sv}av)", (item[0], props, [])))
            root_props = {"children-display": GLib.Variant("s", "submenu")}
            layout = (0, root_props, children)
            inv.return_value(GLib.Variant("(u(ia{sv}av))", (self._menu_revision, layout)))
            return
        if method == "GetGroupProperties":
            ids = params.unpack()[0]
            out = []
            for mid in ids:
                if mid in item_map:
                    out.append((mid, self._build_item_props(item_map[mid])))
            inv.return_value(GLib.Variant("(a(ia{sv}))", (out,)))
            return
        if method == "GetProperty":
            mid, pname = params.unpack()
            if mid in item_map:
                props = self._build_item_props(item_map[mid])
                if pname in props:
                    inv.return_value(GLib.Variant("(v)", (props[pname],)))
                    return
            inv.return_value(GLib.Variant("(v)", (GLib.Variant("b", True),)))
            return
        if method == "AboutToShow":
            inv.return_value(GLib.Variant("(b)", (True,)))
            return
        if method == "Event":
            mid, ev_id, _, _ = params.unpack()
            if ev_id == "clicked":
                if mid == 1:
                    GLib.idle_add(lambda: (self._on_show(), False)[-1])
                elif mid == 2:
                    GLib.idle_add(lambda: (self._on_set_mode("eco"), False)[-1])
                elif mid == 3:
                    GLib.idle_add(lambda: (self._on_set_mode("balanced"), False)[-1])
                elif mid == 4:
                    GLib.idle_add(lambda: (self._on_set_mode("performance"), False)[-1])
                elif mid == 6 and self._on_toggle_autostart:
                    nxt = not self._autostart_enabled
                    GLib.idle_add(lambda n=nxt: (self._on_toggle_autostart(n), False)[-1])
                elif mid == 5:
                    GLib.idle_add(lambda: (self._on_quit(), False)[-1])
            inv.return_value(None)
            return
        inv.return_value(None)

    def _on_menu_get_prop(self, _conn, _sender, _path, _iface, prop_name: str) -> Optional[GLib.Variant]:
        if prop_name == "Version":
            return GLib.Variant("u", 3)
        if prop_name == "Status":
            return GLib.Variant("s", "normal")
        return None
