"""
c4amp-gui — DearPyGui control surface for the Control4 C4-16AMP3-B.

Usage
-----
    c4amp-gui [--host IP]

    python -m c4amp.gui.matrix [--host IP]
"""

from __future__ import annotations

import argparse
import queue
import threading
import time
from typing import Any, Optional

import dearpygui.dearpygui as dpg

from ..amp import C4Amp
from ..sddp import scan_amps
from ..transport import amp_volume_to_percent, signed_byte

NUM_ZONES = 8
NUM_INPUTS = 8
POLL_INTERVAL_S = 5.0
CONNECT_TIMEOUT = 1.0
VOLUME_DEBOUNCE_S = 0.12


# ---------------------------------------------------------------------------
# Colour palette (DearPyGui uses RGBA lists)
# ---------------------------------------------------------------------------
BG = [30, 30, 46, 255]
FG = [205, 214, 244, 255]
ACCENT = [137, 180, 250, 255]
MUTED_CLR = [243, 139, 168, 255]
ACTIVE_CLR = [166, 227, 161, 255]
PANEL_BG = [24, 24, 37, 255]
SLIDER_BG = [49, 50, 68, 255]
BTN_BG = [49, 50, 68, 255]
BTN_HOVER = [69, 71, 90, 255]
SEL_BG = [69, 71, 90, 255]
DIM = [108, 112, 134, 255]


class MatrixApp:
    """DearPyGui application for matrix, volume, mute and tone control."""

    def __init__(self, initial_host: str = "") -> None:
        self.initial_host = initial_host
        self.amp: Optional[C4Amp] = None
        self._lock = threading.Lock()
        self._ui_queue: queue.Queue[tuple[str, tuple[Any, ...]]] = queue.Queue()

        self._connected = False
        self._polling = False
        self._next_poll_at: Optional[float] = None
        self._selected_zone: Optional[int] = None
        self._applying_state = False

        self._selected_inputs = [1 for _ in range(NUM_ZONES)]
        self._volumes = [50 for _ in range(NUM_ZONES)]
        self._muted = [False for _ in range(NUM_ZONES)]
        self._bass = [0 for _ in range(NUM_ZONES)]
        self._treble = [0 for _ in range(NUM_ZONES)]
        self._balance = [0 for _ in range(NUM_ZONES)]
        self._pending_vol: dict[int, tuple[int, float]] = {}

        self._themes: dict[str, int | str] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def run(self) -> None:
        dpg.create_context()
        self._build_themes()
        self._build_ui()

        dpg.create_viewport(
            title="C4 AMP — Matrix Control",
            width=1050,
            height=650,
            min_width=850,
            min_height=560,
        )
        dpg.setup_dearpygui()
        dpg.show_viewport()
        dpg.set_primary_window("primary_window", True)

        if self.initial_host:
            self._do_connect(self.initial_host)

        try:
            while dpg.is_dearpygui_running():
                self._drain_ui_queue()
                self._process_volume_debounce()
                self._process_poll_schedule()
                dpg.render_dearpygui_frame()
        finally:
            with self._lock:
                amp = self.amp
                self.amp = None
            if amp:
                amp.close()
            dpg.destroy_context()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_themes(self) -> None:
        with dpg.theme() as global_theme:
            with dpg.theme_component(dpg.mvAll):
                dpg.add_theme_color(dpg.mvThemeCol_WindowBg, BG)
                dpg.add_theme_color(dpg.mvThemeCol_ChildBg, BG)
                dpg.add_theme_color(dpg.mvThemeCol_PopupBg, PANEL_BG)
                dpg.add_theme_color(dpg.mvThemeCol_Text, FG)
                dpg.add_theme_color(dpg.mvThemeCol_FrameBg, SLIDER_BG)
                dpg.add_theme_color(dpg.mvThemeCol_FrameBgHovered, BTN_HOVER)
                dpg.add_theme_color(dpg.mvThemeCol_FrameBgActive, SEL_BG)
                dpg.add_theme_color(dpg.mvThemeCol_Button, BTN_BG)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, BTN_HOVER)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_Header, SEL_BG)
                dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, BTN_HOVER)
                dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_SliderGrab, ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_SliderGrabActive, ACTIVE_CLR)
                dpg.add_theme_color(dpg.mvThemeCol_TableHeaderBg, PANEL_BG)
                dpg.add_theme_color(dpg.mvThemeCol_TableBorderStrong, SEL_BG)
                dpg.add_theme_color(dpg.mvThemeCol_TableBorderLight, SEL_BG)
                dpg.add_theme_style(dpg.mvStyleVar_WindowRounding, 10)
                dpg.add_theme_style(dpg.mvStyleVar_ChildRounding, 8)
                dpg.add_theme_style(dpg.mvStyleVar_FrameRounding, 6)
                dpg.add_theme_style(dpg.mvStyleVar_GrabRounding, 6)
                dpg.add_theme_style(dpg.mvStyleVar_ItemSpacing, 8, 6)

        with dpg.theme() as active_input_theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, ACTIVE_CLR)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, [188, 242, 183, 255])
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, [138, 203, 142, 255])
                dpg.add_theme_color(dpg.mvThemeCol_Text, [30, 30, 46, 255])

        with dpg.theme() as muted_theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, MUTED_CLR)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, [255, 166, 188, 255])
                dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, [220, 110, 140, 255])
                dpg.add_theme_color(dpg.mvThemeCol_Text, [30, 30, 46, 255])

        with dpg.theme() as selected_zone_theme:
            with dpg.theme_component(dpg.mvSelectable):
                dpg.add_theme_color(dpg.mvThemeCol_Header, ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_HeaderHovered, ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_HeaderActive, ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_Text, [30, 30, 46, 255])

        with dpg.theme() as connect_theme:
            with dpg.theme_component(dpg.mvButton):
                dpg.add_theme_color(dpg.mvThemeCol_Button, ACCENT)
                dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, [170, 205, 255, 255])
                dpg.add_theme_color(dpg.mvThemeCol_Text, [30, 30, 46, 255])

        dpg.bind_theme(global_theme)
        self._themes = {
            "active_input": active_input_theme,
            "muted": muted_theme,
            "selected_zone": selected_zone_theme,
            "connect": connect_theme,
        }

    def _build_ui(self) -> None:
        with dpg.window(tag="primary_window", label="C4 AMP — Matrix Control"):
            self._build_toolbar()
            dpg.add_spacer(height=4)
            self._build_matrix()
            dpg.add_spacer(height=4)
            self._build_detail_panel()
            dpg.add_spacer(height=4)
            dpg.add_text("Ready", tag="status_bar", color=DIM)

    def _build_toolbar(self) -> None:
        with dpg.group(horizontal=True):
            dpg.add_text("Host:", color=FG)
            dpg.add_input_text(
                tag="host_input",
                default_value=self.initial_host,
                width=180,
                on_enter=True,
                callback=self._on_connect,
            )
            dpg.add_button(label="Connect", callback=self._on_connect, tag="connect_button")
            dpg.bind_item_theme("connect_button", self._themes["connect"])
            dpg.add_text("●", tag="status_dot", color=DIM)
            dpg.add_text("Disconnected", tag="connection_text", color=DIM)
            dpg.add_spacer(width=18)
            dpg.add_button(label="Refresh", callback=self._on_refresh)
            dpg.add_button(label="Scan LAN", callback=self._on_scan)

    def _build_matrix(self) -> None:
        with dpg.child_window(tag="matrix_panel", border=True, height=385):
            with dpg.table(
                tag="matrix_table",
                header_row=True,
                row_background=True,
                borders_innerH=True,
                borders_innerV=True,
                borders_outerH=True,
                borders_outerV=True,
                resizable=True,
                policy=dpg.mvTable_SizingStretchProp,
            ):
                dpg.add_table_column(label="Zone", init_width_or_weight=1.2)
                for inp in range(1, NUM_INPUTS + 1):
                    dpg.add_table_column(label=f"In {inp}", init_width_or_weight=0.7)
                dpg.add_table_column(label="Volume", init_width_or_weight=2.4)
                dpg.add_table_column(label="Level", init_width_or_weight=0.7)
                dpg.add_table_column(label="Mute", init_width_or_weight=0.9)

                for zone in range(1, NUM_ZONES + 1):
                    with dpg.table_row():
                        dpg.add_selectable(
                            label=f"Zone {zone}",
                            tag=self._zone_label_tag(zone),
                            callback=self._on_zone_selected,
                            user_data=zone,
                        )
                        for inp in range(1, NUM_INPUTS + 1):
                            tag = self._input_tag(zone, inp)
                            dpg.add_button(
                                label="●" if inp == 1 else "○",
                                tag=tag,
                                width=-1,
                                callback=self._on_input_select,
                                user_data=(zone, inp),
                            )
                            if inp == 1:
                                dpg.bind_item_theme(tag, self._themes["active_input"])

                        dpg.add_slider_int(
                            tag=self._volume_tag(zone),
                            default_value=50,
                            min_value=0,
                            max_value=100,
                            width=-1,
                            callback=self._on_volume_change,
                            user_data=zone,
                        )
                        dpg.add_text("50", tag=self._volume_label_tag(zone), color=ACCENT)
                        dpg.add_button(
                            label="MUTE",
                            tag=self._mute_tag(zone),
                            width=-1,
                            callback=self._on_mute_toggle,
                            user_data=zone,
                        )

    def _build_detail_panel(self) -> None:
        with dpg.child_window(tag="detail_panel", border=True, height=128):
            dpg.add_text("Zone detail", color=ACCENT)
            dpg.add_text("(no zone selected)", tag="detail_zone", color=FG)
            with dpg.group(horizontal=True):
                self._add_tone_control("Bass", "bass_value", self._on_bass_change)
                self._add_tone_control("Treble", "treble_value", self._on_treble_change)
                self._add_tone_control("Balance", "balance_value", self._on_balance_change)

    def _add_tone_control(self, label: str, tag: str, callback: Any) -> None:
        dpg.add_text(f"{label}:")
        dpg.add_input_int(
            tag=tag,
            default_value=0,
            min_value=-10,
            max_value=10,
            min_clamped=True,
            max_clamped=True,
            step=1,
            step_fast=2,
            width=86,
            callback=callback,
        )

    # ------------------------------------------------------------------
    # Tags and basic UI helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _zone_label_tag(zone: int) -> str:
        return f"zone_{zone}_label"

    @staticmethod
    def _input_tag(zone: int, inp: int) -> str:
        return f"zone_{zone}_input_{inp}"

    @staticmethod
    def _volume_tag(zone: int) -> str:
        return f"zone_{zone}_volume"

    @staticmethod
    def _volume_label_tag(zone: int) -> str:
        return f"zone_{zone}_volume_label"

    @staticmethod
    def _mute_tag(zone: int) -> str:
        return f"zone_{zone}_mute"

    def _queue_ui(self, name: str, *args: Any) -> None:
        self._ui_queue.put((name, args))

    def _set_status(self, msg: str, error: bool = False) -> None:
        dpg.set_value("status_bar", msg)
        dpg.configure_item("status_bar", color=MUTED_CLR if error else DIM)

    def _set_connected(self, ok: bool, host: str = "") -> None:
        self._connected = ok
        if ok:
            dpg.set_value("status_dot", "●")
            dpg.configure_item("status_dot", color=ACTIVE_CLR)
            dpg.set_value("connection_text", f"Connected  {host}")
            dpg.configure_item("connection_text", color=ACTIVE_CLR)
            self._next_poll_at = time.monotonic() + 0.1
        else:
            dpg.set_value("status_dot", "●")
            dpg.configure_item("status_dot", color=MUTED_CLR)
            dpg.set_value("connection_text", "Disconnected")
            dpg.configure_item("connection_text", color=MUTED_CLR)
            self._next_poll_at = None

    def _set_zone_input(self, zone: int, inp: int) -> None:
        # inp=0 means disconnected (no routing), which is a valid amp state.
        if not 1 <= zone <= NUM_ZONES or not 0 <= inp <= NUM_INPUTS:
            return
        self._selected_inputs[zone - 1] = inp
        for candidate in range(1, NUM_INPUTS + 1):
            tag = self._input_tag(zone, candidate)
            active = candidate == inp
            dpg.configure_item(tag, label="●" if active else "○")
            dpg.bind_item_theme(tag, self._themes["active_input"] if active else 0)

    def _set_zone_volume(self, zone: int, level: int) -> None:
        if not 1 <= zone <= NUM_ZONES:
            return
        level = max(0, min(100, int(level)))
        self._volumes[zone - 1] = level
        dpg.set_value(self._volume_tag(zone), level)
        dpg.set_value(self._volume_label_tag(zone), str(level))

    def _set_zone_muted(self, zone: int, muted: bool) -> None:
        if not 1 <= zone <= NUM_ZONES:
            return
        self._muted[zone - 1] = muted
        tag = self._mute_tag(zone)
        dpg.configure_item(tag, label="MUTED" if muted else "MUTE")
        dpg.bind_item_theme(tag, self._themes["muted"] if muted else 0)

    def _refresh_detail_values(self) -> None:
        zone = self._selected_zone
        if zone is None:
            return
        idx = zone - 1
        self._applying_state = True
        try:
            dpg.set_value("bass_value", self._bass[idx])
            dpg.set_value("treble_value", self._treble[idx])
            dpg.set_value("balance_value", self._balance[idx])
        finally:
            self._applying_state = False

    # ------------------------------------------------------------------
    # DearPyGui callbacks
    # ------------------------------------------------------------------

    def _on_connect(self, *_: Any) -> None:
        host = str(dpg.get_value("host_input") or "").strip()
        if not host:
            self._show_message("No host", "Enter the amp's IP address first.")
            return
        self._do_connect(host)

    def _on_refresh(self, *_: Any) -> None:
        self._start_poll(force=True)

    def _on_scan(self, *_: Any) -> None:
        self._set_status("Scanning LAN via SDDP/SSDP (3 s)…")

        def run() -> None:
            try:
                devices = scan_amps(timeout=3.0)
                self._queue_ui("scan_results", devices)
            except Exception as exc:
                self._queue_ui("status", f"Scan error: {exc}", True)

        threading.Thread(target=run, daemon=True).start()

    def _on_zone_selected(self, _sender: Any, _app_data: Any, user_data: int) -> None:
        self.select_zone(user_data)

    def _on_input_select(self, _sender: Any, _app_data: Any, user_data: tuple[int, int]) -> None:
        zone, inp = user_data
        if self._selected_inputs[zone - 1] == inp:
            # Clicking the already-active input disconnects the zone.
            self._set_zone_input(zone, 0)
            self._with_amp(lambda amp: amp.input_disconnect(zone))
            self._set_status(f"Zone {zone}: disconnected")
        else:
            self._set_zone_input(zone, inp)
            self._with_amp(lambda amp: amp.input_select(zone, inp))
            self._set_status(f"Zone {zone}: input → {inp}")

    def _on_volume_change(self, _sender: Any, app_data: int, user_data: int) -> None:
        if self._applying_state:
            return
        zone = user_data
        level = int(app_data)
        self._volumes[zone - 1] = level
        dpg.set_value(self._volume_label_tag(zone), str(level))
        self._pending_vol[zone] = (level, time.monotonic() + VOLUME_DEBOUNCE_S)

    def _on_mute_toggle(self, _sender: Any, _app_data: Any, user_data: int) -> None:
        zone = user_data
        new_muted = not self._muted[zone - 1]
        self._set_zone_muted(zone, new_muted)

        def _send(amp: C4Amp) -> None:
            if new_muted:
                amp.mute_on(zone)
            else:
                amp.mute_off(zone)

        self._with_amp(_send)
        self._set_status(f"Zone {zone}: {'muted' if new_muted else 'unmuted'}")

    def _on_bass_change(self, _sender: Any, app_data: int, _user_data: Any) -> None:
        if not self._applying_state and self._selected_zone:
            zone = self._selected_zone
            db = max(-10, min(10, int(app_data)))
            self._bass[zone - 1] = db
            self._with_amp(lambda amp: amp.bass_set(zone, db))

    def _on_treble_change(self, _sender: Any, app_data: int, _user_data: Any) -> None:
        if not self._applying_state and self._selected_zone:
            zone = self._selected_zone
            db = max(-10, min(10, int(app_data)))
            self._treble[zone - 1] = db
            self._with_amp(lambda amp: amp.treble_set(zone, db))

    def _on_balance_change(self, _sender: Any, app_data: int, _user_data: Any) -> None:
        if not self._applying_state and self._selected_zone:
            zone = self._selected_zone
            db = max(-10, min(10, int(app_data)))
            self._balance[zone - 1] = db
            self._with_amp(lambda amp: amp.balance_set(zone, db))

    # ------------------------------------------------------------------
    # Connection and background work
    # ------------------------------------------------------------------

    def _do_connect(self, host: str) -> None:
        self._set_connected(False)
        self._set_status(f"Connecting to {host}…")
        threading.Thread(target=self._connect_thread, args=(host,), daemon=True).start()

    def _connect_thread(self, host: str) -> None:
        try:
            amp = C4Amp(host, timeout=CONNECT_TIMEOUT)
            amp.open()
            amp.query_all()
            with self._lock:
                if self.amp:
                    self.amp.close()
                self.amp = amp
            self._queue_ui("connected", True, host)
            self._queue_ui("poll_now")
        except Exception as exc:
            self._queue_ui("connected", False, "")
            self._queue_ui("status", f"Error: {exc}", True)

    def _with_amp(self, fn: Any) -> None:
        with self._lock:
            amp = self.amp
        if amp is None:
            self._set_status("Not connected.", error=True)
            return

        def run() -> None:
            try:
                fn(amp)
            except Exception as exc:
                self._queue_ui("status", f"Command error: {exc}", True)

        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------------
    # Polling and state application
    # ------------------------------------------------------------------

    def _process_poll_schedule(self) -> None:
        if not self._connected or self._polling or self._next_poll_at is None:
            return
        if time.monotonic() >= self._next_poll_at:
            self._start_poll(force=True)

    def _start_poll(self, force: bool = False) -> None:
        if self._polling and not force:
            return
        with self._lock:
            amp = self.amp
        if amp is None:
            self._set_status("Not connected.", error=True)
            return
        self._polling = True
        self._set_status("Refreshing…")
        threading.Thread(target=self._poll_thread, args=(amp,), daemon=True).start()

    def _poll_thread(self, amp: C4Amp) -> None:
        try:
            responses = amp.query_all()
            self._queue_ui("poll", responses)
        except Exception as exc:
            self._queue_ui("status", f"Poll error: {exc}", True)
        finally:
            self._queue_ui("poll_done")

    def _apply_poll(self, responses: list[tuple[int, str, list[int]]]) -> None:
        ts = time.strftime("%H:%M:%S")
        self._set_status(f"Last refresh {ts} — {len(responses)} packet(s)")
        self._applying_state = True
        try:
            for _mib_type, oid, params in responses:
                if oid == "c4.amp.avol":
                    for idx, raw in enumerate(params[:NUM_ZONES]):
                        self._set_zone_volume(idx + 1, amp_volume_to_percent(raw))
                elif oid == "c4.amp.amut":
                    for idx, raw in enumerate(params[:NUM_ZONES]):
                        self._set_zone_muted(idx + 1, bool(raw))
                elif oid == "c4.amp.ain":
                    for idx, raw in enumerate(params[:NUM_ZONES]):
                        self._set_zone_input(idx + 1, raw)
                elif oid == "c4.amp.abss":
                    self._bass[:len(params[:NUM_ZONES])] = [signed_byte(v) for v in params[:NUM_ZONES]]
                elif oid == "c4.amp.atrb":
                    self._treble[:len(params[:NUM_ZONES])] = [signed_byte(v) for v in params[:NUM_ZONES]]
                elif oid == "c4.amp.abal":
                    self._balance[:len(params[:NUM_ZONES])] = [signed_byte(v) for v in params[:NUM_ZONES]]
            self._refresh_detail_values()
        finally:
            self._applying_state = False

    def _process_volume_debounce(self) -> None:
        if not self._pending_vol:
            return
        now = time.monotonic()
        due = [(zone, level) for zone, (level, when) in self._pending_vol.items() if now >= when]
        for zone, level in due:
            self._pending_vol.pop(zone, None)

            def _send(amp: C4Amp, z: int = zone, v: int = level) -> None:
                amp.volume_set(z, v)

            self._with_amp(_send)
            self._set_status(f"Zone {zone}: volume → {level}")

    # ------------------------------------------------------------------
    # Queue processing and dialogs
    # ------------------------------------------------------------------

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                name, args = self._ui_queue.get_nowait()
            except queue.Empty:
                return

            if name == "status":
                self._set_status(str(args[0]), bool(args[1]) if len(args) > 1 else False)
            elif name == "connected":
                self._set_connected(bool(args[0]), str(args[1]) if len(args) > 1 else "")
            elif name == "poll_now":
                self._start_poll(force=True)
            elif name == "poll":
                self._apply_poll(args[0])
            elif name == "poll_done":
                self._polling = False
                if self._connected:
                    self._next_poll_at = time.monotonic() + POLL_INTERVAL_S
            elif name == "scan_results":
                self._show_scan_results(args[0])

    def _show_message(self, title: str, message: str) -> None:
        tag = "modal_message"
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)
        with dpg.window(label=title, tag=tag, modal=True, no_resize=True, width=430, height=130):
            dpg.add_text(message, wrap=390)
            dpg.add_spacer(height=8)
            dpg.add_button(label="OK", width=90, callback=lambda: dpg.delete_item(tag))

    def _show_scan_results(self, devices: list[dict[str, str]]) -> None:
        if not devices:
            self._show_message("SDDP/SSDP Scan", "No C4 amps found on the LAN.")
            self._set_status("Scan complete — no devices found.")
            return

        tag = "scan_results_modal"
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)
        with dpg.window(label="Found C4 Amps", tag=tag, modal=True, no_resize=True, width=520, height=120 + 42 * len(devices)):
            dpg.add_text("Select an amp to connect:", color=ACCENT)
            for device in devices:
                ip = device.get("_addr", "?")
                model = device.get("model") or device.get("st") or ""
                label = f"{ip}  {model}".strip()
                dpg.add_button(
                    label=label,
                    width=-1,
                    callback=self._on_scan_choice,
                    user_data=(tag, ip),
                )
            dpg.add_spacer(height=4)
            dpg.add_button(label="Cancel", width=120, callback=lambda: dpg.delete_item(tag))

        self._set_status(f"Scan found {len(devices)} device(s).")

    def _on_scan_choice(self, _sender: Any, _app_data: Any, user_data: tuple[str, str]) -> None:
        tag, host = user_data
        if dpg.does_item_exist(tag):
            dpg.delete_item(tag)
        dpg.set_value("host_input", host)
        self._do_connect(host)

    # ------------------------------------------------------------------
    # Zone selection
    # ------------------------------------------------------------------

    def select_zone(self, zone: int) -> None:
        if self._selected_zone is not None:
            dpg.set_value(self._zone_label_tag(self._selected_zone), False)
            dpg.bind_item_theme(self._zone_label_tag(self._selected_zone), 0)
        self._selected_zone = zone
        dpg.set_value(self._zone_label_tag(zone), True)
        dpg.bind_item_theme(self._zone_label_tag(zone), self._themes["selected_zone"])
        dpg.set_value("detail_zone", f"Zone {zone}")
        self._refresh_detail_values()


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="c4amp-gui",
        description="Control4 C4-16AMP3-B matrix GUI.",
    )
    parser.add_argument(
        "--host", default="", metavar="IP",
        help="Amp IP address — connect on launch",
    )
    args = parser.parse_args(argv)

    MatrixApp(initial_host=args.host).run()


if __name__ == "__main__":
    main()