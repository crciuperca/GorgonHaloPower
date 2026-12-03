"""GTK4 / libadwaita front-end for Gorgon Halo Power."""

from __future__ import annotations

import argparse
import json
import sys
import threading
from collections import deque
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gsk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk  # noqa: E402

from .client import Client, ClientError
from .constants import APP_ID, APP_NAME, APP_VERSION, PRESET_ORDER
from .model import FanSettings, Settings
from .session import ensure_tray

CSS = """
.hp-card {
    background-color: @card_bg_color;
    border-radius: 14px;
    border: 1px solid alpha(@window_fg_color, 0.07);
    padding: 18px;
}
.hp-card-title { font-size: 13pt; font-weight: 700; }
.hp-eyebrow {
    font-size: 8pt;
    font-weight: 700;
    letter-spacing: 1.5px;
    color: alpha(@window_fg_color, 0.55);
}
.hp-hero { font-size: 44pt; font-weight: 800; letter-spacing: -1.5px; }
.hp-dim { color: alpha(@window_fg_color, 0.62); font-size: 9pt; }
.hp-row-title { font-weight: 600; }
.hp-value { font-weight: 700; font-feature-settings: "tnum"; }
.hp-metric-label {
    font-size: 8pt;
    font-weight: 700;
    letter-spacing: .8px;
    color: alpha(@window_fg_color, 0.55);
}
.hp-metric-value { font-size: 17pt; font-weight: 800; font-feature-settings: "tnum"; }
.hp-pill {
    border-radius: 99px;
    padding: 3px 10px;
    font-size: 9pt;
    font-weight: 700;
    background-color: alpha(@accent_bg_color, 0.16);
    color: @accent_color;
}
.hp-pill.ok {
    background-color: alpha(#2ec27e, 0.18);
    color: #2ec27e;
}
.hp-pill.warn {
    background-color: alpha(#f5a623, 0.18);
    color: #e08900;
}
.hp-pill.bad {
    background-color: alpha(#e01b24, 0.18);
    color: #e01b24;
}
.hp-preset {
    border-radius: 10px;
    padding: 8px 8px;
    background-color: alpha(@window_fg_color, 0.055);
}
.hp-preset:hover { background-color: alpha(@window_fg_color, 0.10); }
.hp-preset-title { font-weight: 700; font-size: 9pt; }
.hp-preset-watts {
    font-size: 8pt;
    color: alpha(@window_fg_color, 0.62);
    font-feature-settings: "tnum";
}
.hp-warning {
    color: #c97a00;
    font-size: 9pt;
}
.hp-ok { color: #2ec27e; font-size: 9pt; }
.hp-mono { font-family: monospace; font-size: 9pt; }
"""

PRESET_INFO = {
    "remote": ("Remote", "25 W"),
    "eco": ("Eco", "35 W"),
    "balanced": ("Echilibrat", "55 W"),
    "local": ("LLM local", "90 W"),
    "max": ("Maxim", "120 W"),
}

EPP_LABELS = {
    "power": "Power · economie maximă",
    "balance_power": "Balance power",
    "balance_performance": "Balance performance",
    "performance": "Performance",
    "default": "Default",
    "custom": "Custom",
}

PROFILE_LABELS = {
    "low-power": "Low power",
    "balanced": "Balanced",
    "performance": "Performance",
    "quiet": "Quiet",
    "cool": "Cool",
}

DPM_LABELS = {
    "auto": "Auto",
    "low": "Low · economie",
    "high": "High · performanță",
}


def fmt_w(value: float | int | None) -> str:
    return f"{value:.0f} W" if value is not None else "—"


def fmt_temp(value: float | None) -> str:
    return f"{value:.0f} °C" if value is not None else "—"


def fmt_cpu_mhz(value: float | int | None) -> str:
    if value is None:
        return "—"
    return f"{value / 1000:.2f} GHz"


def fmt_mhz(value: float | int | None) -> str:
    return f"{int(value)} MHz" if value is not None else "—"


def _rgba(r: float, g: float, b: float, a: float) -> Gdk.RGBA:
    color = Gdk.RGBA()
    color.red = r
    color.green = g
    color.blue = b
    color.alpha = a
    return color


def _rect(x: float, y: float, width: float, height: float) -> Graphene.Rect:
    rect = Graphene.Rect()
    rect.init(x, y, width, height)
    return rect


def make_card(title: str | None = None, subtitle: str | None = None) -> Gtk.Box:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    card.add_css_class("hp-card")
    if title:
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        label = Gtk.Label(label=title, xalign=0)
        label.add_css_class("hp-card-title")
        head.append(label)
        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
            sub.add_css_class("hp-dim")
            head.append(sub)
        card.append(head)
    return card


def add_note(card: Gtk.Box, text: str, css: str = "hp-dim") -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0, wrap=True)
    label.add_css_class(css)
    card.append(label)
    return label


def separator() -> Gtk.Separator:
    sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
    sep.set_margin_top(2)
    sep.set_margin_bottom(2)
    return sep


class SliderControl(Gtk.Box):
    def __init__(
        self,
        title: str,
        subtitle: str,
        minimum: float,
        maximum: float,
        step: float,
        formatter: Callable[[float], str],
        on_change: Callable[[float], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self._formatter = formatter
        self._on_change = on_change
        self._updating = False

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title_label = Gtk.Label(label=title, xalign=0, hexpand=True)
        title_label.add_css_class("hp-row-title")
        self.value_label = Gtk.Label(label=formatter(minimum), xalign=1)
        self.value_label.add_css_class("hp-value")
        head.append(title_label)
        head.append(self.value_label)
        self.append(head)

        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
            sub.add_css_class("hp-dim")
            self.append(sub)

        self.scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, minimum, maximum, step
        )
        self.scale.set_draw_value(False)
        self.scale.set_hexpand(True)
        self.scale.set_size_request(-1, 34)
        self.scale.connect("value-changed", self._changed)
        self.append(self.scale)

    def _changed(self, scale: Gtk.Scale) -> None:
        value = scale.get_value()
        self.value_label.set_label(self._formatter(value))
        if not self._updating and self._on_change:
            self._on_change(value)

    def set_value(self, value: float) -> None:
        self._updating = True
        try:
            self.scale.set_value(value)
            self.value_label.set_label(self._formatter(value))
        finally:
            self._updating = False

    def get_value(self) -> float:
        return self.scale.get_value()

    def set_range(self, minimum: float, maximum: float, step: float | None = None) -> None:
        adj = self.scale.get_adjustment()
        if maximum <= minimum:
            maximum = minimum + 1
        adj.set_lower(minimum)
        adj.set_upper(maximum)
        if step:
            adj.set_step_increment(step)
            adj.set_page_increment(max(step, (maximum - minimum) / 10))
        value = self.get_value()
        if value < minimum or value > maximum:
            self.set_value(max(minimum, min(maximum, value)))

    def set_sensitive(self, sensitive: bool) -> None:  # type: ignore[override]
        super().set_sensitive(sensitive)


class SwitchControl(Gtk.Box):
    def __init__(
        self,
        title: str,
        subtitle: str,
        active: bool,
        on_change: Callable[[bool], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._on_change = on_change
        self._updating = False

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        title_label = Gtk.Label(label=title, xalign=0)
        title_label.add_css_class("hp-row-title")
        text.append(title_label)
        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
            sub.add_css_class("hp-dim")
            text.append(sub)
        self.append(text)

        self.switch = Gtk.Switch(active=active, valign=Gtk.Align.CENTER)
        self.switch.connect("notify::active", self._changed)
        self.append(self.switch)

    def _changed(self, switch: Gtk.Switch, _param: Any) -> None:
        if not self._updating and self._on_change:
            self._on_change(switch.get_active())

    def set_active(self, active: bool) -> None:
        self._updating = True
        try:
            self.switch.set_active(active)
        finally:
            self._updating = False

    def get_active(self) -> bool:
        return self.switch.get_active()


class ComboControl(Gtk.Box):
    def __init__(
        self,
        title: str,
        subtitle: str,
        options: list[tuple[str, str]],
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._on_change = on_change
        self._updating = False
        self._ids: list[str] = []

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        title_label = Gtk.Label(label=title, xalign=0)
        title_label.add_css_class("hp-row-title")
        text.append(title_label)
        if subtitle:
            sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
            sub.add_css_class("hp-dim")
            text.append(sub)
        self.append(text)

        self.dropdown = Gtk.DropDown.new_from_strings([label for _, label in options])
        self.dropdown.set_valign(Gtk.Align.CENTER)
        self.dropdown.connect("notify::selected", self._changed)
        self.append(self.dropdown)
        self.set_options(options)

    def _changed(self, dropdown: Gtk.DropDown, _param: Any) -> None:
        if self._updating:
            return
        identifier = self.get_id()
        if identifier is not None and self._on_change:
            self._on_change(identifier)

    def set_options(self, options: list[tuple[str, str]]) -> None:
        self._updating = True
        try:
            current = self.get_id()
            self._ids = [identifier for identifier, _ in options]
            self.dropdown.set_model(Gtk.StringList.new([label for _, label in options]))
            if current in self._ids:
                self.dropdown.set_selected(self._ids.index(current))
            elif self._ids:
                self.dropdown.set_selected(0)
        finally:
            self._updating = False

    def get_id(self) -> str | None:
        index = self.dropdown.get_selected()
        if index < 0 or index >= len(self._ids):
            return None
        return self._ids[index]

    def set_id(self, identifier: str) -> None:
        self._updating = True
        try:
            if identifier in self._ids:
                self.dropdown.set_selected(self._ids.index(identifier))
        finally:
            self._updating = False


class MetricTile(Gtk.Box):
    def __init__(self, label: str) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.add_css_class("hp-metric")
        title = Gtk.Label(label=label.upper(), xalign=0)
        title.add_css_class("hp-metric-label")
        self.value = Gtk.Label(label="—", xalign=0)
        self.value.add_css_class("hp-metric-value")
        self.detail = Gtk.Label(label="", xalign=0)
        self.detail.add_css_class("hp-dim")
        self.append(title)
        self.append(self.value)
        self.append(self.detail)

    def set(self, value: str, detail: str = "") -> None:
        self.value.set_label(value)
        self.detail.set_label(detail)


class Sparkline(Gtk.Widget):
    """A tiny bar/point history chart drawn with GSK, no cairo required."""

    def __init__(self) -> None:
        super().__init__()
        self.set_size_request(-1, 74)
        self.set_hexpand(True)
        self._power: deque[float] = deque(maxlen=120)
        self._temp: deque[float] = deque(maxlen=120)

    def push(self, power: float | None, temp: float | None) -> None:
        if power is not None:
            self._power.append(power)
        if temp is not None:
            self._temp.append(temp)
        self.queue_draw()

    def do_snapshot(self, snapshot: Gtk.Snapshot) -> None:  # type: ignore[override]
        width = self.get_width()
        height = self.get_height()
        if width <= 1 or height <= 1:
            return

        grid = _rgba(0.5, 0.5, 0.5, 0.14)
        for idx in range(1, 4):
            y = height * idx / 4
            snapshot.append_color(grid, _rect(0, y, width, 1))

        max_samples = 120
        bar_width = max(1.0, width / max_samples)
        power_color = _rgba(1.0, 0.55, 0.20, 0.55)
        for index, value in enumerate(self._power):
            norm = max(0.0, min(1.0, value / 150.0))
            bar_height = max(1.0, norm * (height - 6))
            x = width - (len(self._power) - index) * bar_width
            snapshot.append_color(
                power_color,
                _rect(x, height - bar_height, max(1.0, bar_width - 1.2), bar_height),
            )

        temp_color = _rgba(0.35, 0.65, 1.0, 0.95)
        for index, value in enumerate(self._temp):
            norm = max(0.0, min(1.0, (value - 30) / 75.0))
            y = height - norm * (height - 8) - 4
            x = width - (len(self._temp) - index) * bar_width
            snapshot.append_color(
                temp_color, _rect(x, y, max(1.5, bar_width - 1.0), 2)
            )


class GorgonHaloPowerWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, client: Client) -> None:
        super().__init__(application=application)
        self.client = client
        self.status: dict[str, Any] | None = None
        self.caps: dict[str, Any] = {}
        self._caps_key = ""
        self._loading = False
        self._dirty = False
        self._busy = False
        self._polling = False
        self._offline = False
        self._settings_shown: Settings | None = None
        self._fan_settings: FanSettings | None = None
        self._fan_dirty = False
        self._fan_busy = False
        self._sparkline_power: deque[float] = deque(maxlen=120)
        self._sparkline_temp: deque[float] = deque(maxlen=120)
        self._poll_source: int | None = None

        self.set_title(APP_NAME)
        self.set_default_size(940, 880)
        self.set_size_request(620, 560)

        self._install_css()
        self._build_actions()
        self._build_ui()
        self._start_polling()

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def _install_css(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _build_actions(self) -> None:
        for name, callback in (
            ("refresh", self._on_refresh),
            ("doctor", self._on_doctor),
            ("about", self._on_about),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.get_application().add_action(action)

    def _build_ui(self) -> None:
        self.toolbar = Adw.ToolbarView()
        self.header = Adw.HeaderBar()
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.title_label = Gtk.Label(label=APP_NAME)
        self.title_label.add_css_class("title")
        self.subtitle_label = Gtk.Label(label="AMD Strix Halo")
        self.subtitle_label.add_css_class("subtitle")
        title_box.append(self.title_label)
        title_box.append(self.subtitle_label)
        self.header.set_title_widget(title_box)

        menu = Gio.Menu()
        menu.append("Reîmprospătează", "app.refresh")
        menu.append("Diagnostic", "app.doctor")
        menu.append("Despre Gorgon Halo Power", "app.about")
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.set_menu_model(menu)
        self.header.pack_end(menu_button)
        self.toolbar.add_top_bar(self.header)

        self.banner = Adw.Banner(title="Serviciul Gorgon Halo Power nu rulează")
        self.banner.set_button_label("Reîncearcă")
        self.banner.connect("button-clicked", lambda *_: self._force_poll())
        self.banner.set_revealed(False)
        self.toolbar.add_top_bar(self.banner)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_vexpand(True)
        self.scrolled = scrolled
        clamp = Adw.Clamp(maximum_size=850, tightening_threshold=640)
        scrolled.set_child(clamp)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.content.set_margin_top(18)
        self.content.set_margin_bottom(24)
        self.content.set_margin_start(18)
        self.content.set_margin_end(18)
        clamp.set_child(self.content)
        self.toolbar.set_content(scrolled)

        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(self.toolbar)
        self.set_content(self.toasts)

        self._build_power_card()
        self._build_metrics_card()
        self._build_cpu_card()
        self._build_gpu_card()
        self._build_fan_card()
        self._build_npu_card()
        self._build_firmware_card()
        self._build_smu_card()
        self._build_footer()

    def _build_power_card(self) -> None:
        card = make_card()
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, hexpand=True)
        eyebrow = Gtk.Label(label="CONSUM ȚINTĂ", xalign=0)
        eyebrow.add_css_class("hp-eyebrow")
        self.hero = Gtk.Label(label="55 W", xalign=0)
        self.hero.add_css_class("hp-hero")
        hero_sub = Gtk.Label(
            label="Pachet CPU + GPU + NPU. Cu RyzenAdj limita este scrisă direct în SMU.",
            xalign=0,
            wrap=True,
        )
        hero_sub.add_css_class("hp-dim")
        left.append(eyebrow)
        left.append(self.hero)
        left.append(hero_sub)
        self.hero_sub = hero_sub
        head.append(left)
        self.pill = Gtk.Label(label="offline")
        self.pill.add_css_class("hp-pill")
        self.pill.set_valign(Gtk.Align.START)
        head.append(self.pill)
        card.append(head)

        self.watts = SliderControl(
            "Limită de putere",
            "15 W pentru sarcini ușoare, 130 W pentru inferență locală.",
            15,
            130,
            1,
            lambda value: f"{int(value)} W",
            self._on_control_changed,
        )
        self.watts.set_value(55)
        card.append(self.watts)

        presets = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        for name in PRESET_ORDER:
            title, watts = PRESET_INFO[name]
            button = Gtk.Button()
            button.add_css_class("hp-preset")
            button.set_tooltip_text(f"Aplică scenariul {title}")
            child = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            title_label = Gtk.Label(label=title)
            title_label.add_css_class("hp-preset-title")
            watts_label = Gtk.Label(label=watts)
            watts_label.add_css_class("hp-preset-watts")
            child.append(title_label)
            child.append(watts_label)
            button.set_child(child)
            button.connect("clicked", lambda _button, preset_name=name: self._on_preset(preset_name))
            presets.append(button)
        card.append(presets)

        apply_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.result_label = Gtk.Label(label="", xalign=0, hexpand=True, wrap=True)
        self.result_label.add_css_class("hp-dim")
        self.spinner = Gtk.Spinner()
        apply_row.append(self.result_label)
        apply_row.append(self.spinner)
        self.reset_button = Gtk.Button(label="Resetează")
        self.reset_button.add_css_class("flat")
        self.reset_button.connect("clicked", lambda *_: self._on_reset())
        self.apply_button = Gtk.Button(label="Aplică")
        self.apply_button.add_css_class("suggested-action")
        self.apply_button.connect("clicked", lambda *_: self._apply())
        self.apply_button.set_sensitive(False)
        apply_row.append(self.reset_button)
        apply_row.append(self.apply_button)
        card.append(apply_row)
        card.append(separator())
        self.autostart_switch = SwitchControl(
            "Reaplică la pornire",
            "Salvează setările curente și le aplică automat la fiecare boot.",
            True,
            self._on_autostart_changed,
        )
        card.append(self.autostart_switch)
        self.content.append(card)

    def _build_metrics_card(self) -> None:
        card = make_card()
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        self.metric_power = MetricTile("Pachet")
        self.metric_cpu = MetricTile("CPU")
        self.metric_gpu = MetricTile("GPU")
        self.metric_ram = MetricTile("RAM")
        for tile in (self.metric_power, self.metric_cpu, self.metric_gpu, self.metric_ram):
            row.append(tile)
        card.append(row)

        legend = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        power_legend = Gtk.Label(label="— putere (W)")
        power_legend.add_css_class("hp-dim")
        temp_legend = Gtk.Label(label="— temperatură (°C)")
        temp_legend.add_css_class("hp-dim")
        legend.append(power_legend)
        legend.append(temp_legend)
        card.append(legend)
        self.sparkline = Sparkline()
        card.append(self.sparkline)
        self.content.append(card)

    def _build_cpu_card(self) -> None:
        card = make_card("Procesor", "Ryzen AI Max · 16 nuclee / 32 fire · amd-pstate EPP")
        self.cpu_slider = SliderControl(
            "Frecvență maximă",
            "Plafonul se aplică tuturor nucleelor. Boost-ul poate depăși acest plafon doar dacă este activ.",
            600,
            5250,
            100,
            fmt_cpu_mhz,
            self._on_control_changed,
        )
        self.cpu_slider.set_value(3100)
        card.append(self.cpu_slider)
        card.append(separator())
        self.boost = SwitchControl(
            "Boost (turbo)",
            "Permite procesorului să urce peste frecvența de bază.",
            True,
            self._on_control_changed,
        )
        card.append(self.boost)
        card.append(separator())
        self.epp = ComboControl(
            "Energy Performance Preference",
            "Cât de agresiv urcă frecvența la sarcini scurte.",
            [(value, EPP_LABELS.get(value, value)) for value in ("power", "balance_power", "balance_performance", "performance")],
            self._on_control_changed,
        )
        card.append(self.epp)
        card.append(separator())
        self.governor = ComboControl(
            "Guvernator",
            "Cu amd-pstate, `powersave` scalează dinamic; `performance` ține frecvența sus.",
            [("powersave", "powersave"), ("performance", "performance")],
            self._on_control_changed,
        )
        card.append(self.governor)
        self.cpu_note = add_note(card, "")
        self.cpu_note.set_visible(False)
        self.content.append(card)

    def _build_gpu_card(self) -> None:
        card = make_card("GPU integrat", "RDNA 3.5 · pachet comun cu CPU · SCLK 600–3000 MHz")
        self.dpm = ComboControl(
            "Nivel DPM",
            "Auto lasă driverul să decidă; High ține GPU-ul la frecvență mare.",
            [(value, DPM_LABELS[value]) for value in ("auto", "low", "high")],
            self._on_control_changed,
        )
        card.append(self.dpm)
        card.append(separator())
        self.gpu_cap = SwitchControl(
            "Plafonează frecvența GPU",
            "Scrie în tabela overdrive amdgpu (pp_od_clk_voltage).",
            False,
            self._on_gpu_cap_changed,
        )
        card.append(self.gpu_cap)
        self.gpu_slider = SliderControl(
            "SCLK maxim",
            "Sub 1000 MHz GPU-ul consumă puțin; 3000 MHz este maximul overdrive-ului.",
            600,
            3000,
            50,
            fmt_mhz,
            self._on_control_changed,
        )
        self.gpu_slider.set_value(3000)
        self.gpu_slider.set_sensitive(False)
        card.append(self.gpu_slider)
        self.gpu_note = add_note(
            card,
            "Overclocking-ul GPU depinde de `amdgpu.ppfeaturemask` și de BIOS. "
            "Dacă scrierea este refuzată, aplicația îți va spune.",
        )
        self.content.append(card)

    def _build_fan_card(self) -> None:
        card = make_card(
            "Ventilatoare",
            "EC/BIOS · două ventilatoare CPU + unul de sistem · curbă hardware sau firmware",
        )
        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.fan_status = Gtk.Label(label="Se detectează…", xalign=0, hexpand=True)
        self.fan_status.add_css_class("hp-row-title")
        self.fan_temp = Gtk.Label(label="", xalign=1)
        self.fan_temp.add_css_class("hp-dim")
        status_row.append(self.fan_status)
        status_row.append(self.fan_temp)
        card.append(status_row)

        self.fan_controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.fan_mode = ComboControl(
            "Mod",
            "Auto lasă EC-ul să decidă; Curbă folosește pragurile de mai jos; Fix ține un nivel constant.",
            [("auto", "Auto (firmware)"), ("curve", "Curbă"), ("fixed", "Viteză fixă")],
            self._on_fan_changed,
        )
        self.fan_controls.append(self.fan_mode)
        self.fan_controls.append(separator())

        self.fan_curve_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        curve_label = Gtk.Label(label="Praguri de temperatură pentru treptele 20/40/60/80/100%", xalign=0)
        curve_label.add_css_class("hp-row-title")
        self.fan_curve_box.append(curve_label)
        self.fan_points_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        self.fan_spins: list[Gtk.SpinButton] = []
        for percent in (20, 40, 60, 80, 100):
            cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            label = Gtk.Label(label=f"{percent}%")
            label.add_css_class("hp-dim")
            spin = Gtk.SpinButton.new_with_range(20, 100, 1)
            spin.set_hexpand(True)
            spin.set_digits(0)
            spin.connect("value-changed", self._on_fan_changed)
            cell.append(label)
            cell.append(spin)
            self.fan_points_box.append(cell)
            self.fan_spins.append(spin)
        self.fan_curve_box.append(self.fan_points_box)
        hint = Gtk.Label(
            label="Temperaturile trebuie să crească de la 20% la 100%. "
            "Rampdown-ul se calculează automat cu 5 °C sub rampup.",
            xalign=0,
            wrap=True,
        )
        hint.add_css_class("hp-dim")
        self.fan_curve_box.append(hint)
        self.fan_controls.append(self.fan_curve_box)

        self.fan_level = SliderControl(
            "Nivel fix",
            "0 = oprit, 1 = 20%, 5 = 100%.",
            0,
            5,
            1,
            lambda value: f"{int(value) * 20}%",
            self._on_fan_changed,
        )
        self.fan_controls.append(self.fan_level)
        self.fan_controls.append(separator())

        apply_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.fan_hint = Gtk.Label(label="", xalign=0, hexpand=True, wrap=True)
        self.fan_hint.add_css_class("hp-dim")
        self.fan_spinner = Gtk.Spinner()
        self.fan_apply = Gtk.Button(label="Aplică ventilatoarele")
        self.fan_apply.connect("clicked", lambda *_: self._apply_fan())
        self.fan_apply.set_sensitive(False)
        apply_row.append(self.fan_hint)
        apply_row.append(self.fan_spinner)
        apply_row.append(self.fan_apply)
        self.fan_controls.append(apply_row)
        self.fan_controls.set_visible(False)
        card.append(self.fan_controls)

        self.fan_note = add_note(card, "")
        self.content.append(card)

    def _build_npu_card(self) -> None:
        card = make_card("NPU · XDNA 2", "Driver amdxdna · fără interfață de frecvență în kernelul mainline")
        self.npu_switch = SwitchControl(
            "Pornește NPU",
            "Oprit eliberează driverul PCI și reduce consumul de repaus; repornirea îl readuce pentru aplicații AI.",
            True,
            self._on_control_changed,
        )
        card.append(self.npu_switch)
        card.append(separator())
        status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_title = Gtk.Label(label="Stare driver", xalign=0, hexpand=True)
        status_title.add_css_class("hp-row-title")
        self.npu_status = Gtk.Label(label="—", xalign=1)
        self.npu_status.add_css_class("hp-value")
        status_row.append(status_title)
        status_row.append(self.npu_status)
        card.append(status_row)
        add_note(
            card,
            "Underclock/overclock pentru NPU nu este expus de kernel. Poți doar să-l lași activ sau să-l oprești.",
        )
        self.content.append(card)

    def _build_firmware_card(self) -> None:
        card = make_card(
            "Profil firmware",
            "Modul ACPI al platformei (BIOS/EC). Poate schimba limitele de putere, ventilatoarele și plafonul CPU.",
        )
        self.profile = ComboControl(
            "Platform profile",
            "Scris în /sys/firmware/acpi/platform_profile.",
            [("low-power", "Low power"), ("balanced", "Balanced"), ("performance", "Performance")],
            self._on_control_changed,
        )
        card.append(self.profile)
        self.ppd_note = add_note(
            card,
            "power-profiles-daemon poate rescrie acest profil când se schimbă sursa de alimentare.",
        )
        self.content.append(card)

    def _build_smu_card(self) -> None:
        card = make_card(
            "SMU · RyzenAdj",
            "Limitele SMU se aplică imediat și se pierd la reboot. Necesită root, Secure Boot dezactivat și acces /dev/mem.",
        )
        self.smu_status = Gtk.Label(label="Se verifică…", xalign=0, wrap=True)
        self.smu_status.add_css_class("hp-dim")
        card.append(self.smu_status)
        card.append(separator())
        self.tctl = SliderControl(
            "Limită termică Tctl",
            "Temperatura la care SMU reduce automat puterea.",
            60,
            110,
            1,
            lambda value: f"{int(value)} °C",
            self._on_control_changed,
        )
        card.append(self.tctl)
        card.append(separator())
        self.co = SliderControl(
            "Curve Optimizer (undervolt)",
            "0 = oprit. Valori negative reduc tensiunea; pot cauza instabilitate. Se aplică doar la apăsarea Aplică.",
            -30,
            0,
            1,
            lambda value: f"{int(value)}" if int(value) else "oprit",
            self._on_control_changed,
        )
        card.append(self.co)
        self.smu_note = add_note(
            card,
            "Dacă RyzenAdj lipsește, aplică `sudo ./install.sh --with-ryzenadj` sau instalează-l manual.",
        )
        self.content.append(card)

    def _build_footer(self) -> None:
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.footer_label = Gtk.Label(label=f"{APP_NAME} {APP_VERSION}", xalign=0, hexpand=True)
        self.footer_label.add_css_class("hp-dim")
        self.last_label = Gtk.Label(label="", xalign=1)
        self.last_label.add_css_class("hp-dim")
        footer.append(self.footer_label)
        footer.append(self.last_label)
        self.content.append(footer)

    # ------------------------------------------------------------------
    # polling
    # ------------------------------------------------------------------
    def _start_polling(self) -> None:
        self._force_poll()
        self._poll_source = GLib.timeout_add(1000, self._poll)

    def _force_poll(self) -> None:
        if self._polling:
            return
        self._polling = True
        threading.Thread(target=self._poll_worker, daemon=True).start()

    def _poll(self) -> bool:
        self._force_poll()
        return True

    def _poll_worker(self) -> None:
        try:
            data = self.client.status()
        except ClientError as exc:
            GLib.idle_add(self._poll_failed, str(exc))
            return
        GLib.idle_add(self._poll_done, data)

    def _poll_failed(self, message: str) -> bool:
        self._polling = False
        self._offline = True
        lowered = message.lower()
        if "acces" in lowered or "permisiune" in lowered:
            self.banner.set_title("Acces refuzat la serviciul Gorgon Halo Power")
        else:
            self.banner.set_title("Serviciul Gorgon Halo Power nu rulează")
        self.banner.set_tooltip_text(message)
        self.banner.set_revealed(True)
        self.pill.set_label("offline")
        self._set_pill_style("bad")
        self.apply_button.set_sensitive(False)
        self.autostart_switch.set_sensitive(False)
        self.fan_apply.set_sensitive(False)
        return False

    def _poll_done(self, data: dict[str, Any]) -> bool:
        self._polling = False
        self._offline = False
        self.banner.set_revealed(False)
        self.autostart_switch.set_sensitive(not self._busy)
        first = self.status is None
        self.status = data
        caps = data.get("caps") or {}
        self._apply_caps(caps)

        sensors = data.get("sensors") or {}
        self.metric_power.set(fmt_w(sensors.get("package_w")), "PPT pachet")
        self.metric_cpu.set(fmt_temp(sensors.get("cpu_temp_c")), f"{sensors.get('cpu_avg_mhz') or '—'} MHz")
        self.metric_gpu.set(fmt_temp(sensors.get("gpu_temp_c")), f"{sensors.get('gpu_sclk_mhz') or '—'} MHz")
        self.metric_ram.set(
            f"{sensors.get('ram_used_gib') or '—'} GiB",
            f"din {sensors.get('ram_total_gib') or '—'} GiB",
        )
        self.sparkline.push(sensors.get("package_w"), sensors.get("cpu_temp_c"))
        self.npu_status.set_label(str(sensors.get("npu_state") or "—"))
        self.last_label.set_label(
            f"ultima aplicare: {data.get('state', {}).get('last_applied') or '—'}"
        )
        self._update_pill()
        self._update_smu_status(caps)
        self.footer_label.set_label(
            f"{APP_NAME} {APP_VERSION} · {caps.get('kernel', '')}"
            + (" · simulare" if data.get("dry_run") else "")
        )

        state = data.get("state") or {}
        self._loading = True
        try:
            self.autostart_switch.set_active(bool(state.get("autostart")))
        finally:
            self._loading = False

        settings = Settings.from_mapping(data.get("settings") or {})
        if first or (not self._dirty and settings != self._settings_shown):
            self._load_settings(settings)
        fan_data = data.get("fan") or {}
        fan_settings = FanSettings.from_mapping(fan_data.get("settings") or {})
        if first or (not self._fan_dirty and fan_settings != self._fan_settings):
            self._load_fan(fan_settings)
        self._update_fan_status(fan_data, caps)
        current_profile = (data.get("current") or {}).get("platform_profile") or ""
        if current_profile and settings.platform_profile and current_profile != settings.platform_profile:
            self.ppd_note.set_label(
                f"Profilul firmware curent este „{current_profile}”, diferit de cel aplicat. "
                "power-profiles-daemon sau BIOS-ul l-a schimbat; reaplică presetul dorit."
            )
            self.ppd_note.add_css_class("hp-warning")
        else:
            self.ppd_note.set_label(
                "power-profiles-daemon poate rescrie acest profil când se schimbă sursa de alimentare."
            )
            self.ppd_note.remove_css_class("hp-warning")
        if not self._busy and self._settings_shown is not None:
            if self._gather(auto_cpu=False) == self._settings_shown:
                self._set_dirty(False)
        return False

    def _apply_caps(self, caps: dict[str, Any]) -> None:
        key = json.dumps(caps, sort_keys=True)
        if key == self._caps_key:
            self._update_pill()
            return
        self._caps_key = key
        self.caps = caps
        machine = caps.get("machine") or "AMD Strix Halo"
        self.subtitle_label.set_label(machine)

        profiles = caps.get("platform_profiles") or []
        if profiles:
            self.profile.set_options(
                [(value, PROFILE_LABELS.get(value, value)) for value in profiles]
            )
            self.profile.set_sensitive(True)
        else:
            self.profile.set_sensitive(False)

        epp = caps.get("epp_options") or []
        if epp:
            self.epp.set_options([(value, EPP_LABELS.get(value, value)) for value in epp])

        governors = caps.get("governors") or []
        if governors:
            self.governor.set_options([(value, value) for value in governors])

        cpu_min = int(caps.get("cpu_min_mhz") or 600)
        cpu_max = int(caps.get("cpu_max_mhz") or 5250)
        self.cpu_slider.set_range(cpu_min, cpu_max, 100)
        self.boost.set_sensitive(bool(caps.get("cpu_boost")))
        hw_max = int(caps.get("cpu_hw_max_mhz") or cpu_max)
        if hw_max > cpu_max + 50:
            self.cpu_note.set_label(
                f"Profilul firmware limitează CPU la {cpu_max / 1000:.2f} GHz "
                f"(max hardware {hw_max / 1000:.2f} GHz). Aplică presetul Echilibrat/LLM local "
                "sau alege Balanced/Performance pentru deblocare."
            )
            self.cpu_note.set_visible(True)
        else:
            self.cpu_note.set_visible(False)

        od = bool(caps.get("od_available"))
        od_unlocked = od and bool(caps.get("od_overdrive"))
        self.gpu_cap.set_sensitive(od_unlocked)
        self.gpu_slider.set_sensitive(od_unlocked and self.gpu_cap.get_active())
        od_min = int(caps.get("od_min_mhz") or 600)
        od_max = int(caps.get("od_max_mhz") or 3000)
        self.gpu_slider.set_range(od_min, od_max, 50)
        if od and not caps.get("od_overdrive"):
            self.gpu_note.set_label(
                "Plafonul SCLK este blocat: `amdgpu.ppfeaturemask` nu are bitul 0x4000. "
                "Adaugă bitul 0x4000 (de exemplu `amdgpu.ppfeaturemask=0xfff7ffff`) în GRUB, "
                "rulează `update-grub` și repornește. DPM-ul (low/high) funcționează și fără el."
            )
            self.gpu_note.add_css_class("hp-warning")
        else:
            self.gpu_note.set_label(
                "Overclocking-ul GPU depinde de `amdgpu.ppfeaturemask` și de BIOS. "
                "Dacă scrierea este refuzată, aplicația îți va spune."
            )
            self.gpu_note.remove_css_class("hp-warning")

        npu = bool(caps.get("npu"))
        self.npu_switch.set_sensitive(npu)
        fan_ec = caps.get("fan_kind") == "ec"
        self.fan_controls.set_visible(fan_ec)
        self.fan_note.set_visible(not fan_ec)
        if not fan_ec:
            self.fan_note.set_label(
                "EVO-X5 Pro nu expune PWM/EC în kernel: cele 3 ventilatoare sunt "
                "conduse de BIOS/EC. Setează curba din BIOS (dacă există Smart Fan) sau folosește "
                "modurile P-MODE / profilul firmware. Pentru plăcile Sixunited AXB35 "
                "există driverul experimental `ec_su_axb35`, pe care aplicația îl "
                "detectează automat dacă este instalat."
            )
        self._update_fan_sensitivity()
        self._update_pill()

    def _update_pill(self) -> None:
        if self._offline:
            self.pill.set_label("offline")
            self._set_pill_style("bad")
            return
        caps = self.caps
        if caps.get("ryzenadj"):
            self.pill.set_label("SMU activ")
            self._set_pill_style("ok")
            self.pill.set_tooltip_text(caps.get("ryzenadj_path") or "")
        elif self.status and self.status.get("dry_run"):
            self.pill.set_label("simulare")
            self._set_pill_style("warn")
            self.pill.set_tooltip_text("Mod demonstrație: nu se scrie în hardware.")
        else:
            self.pill.set_label("aproximativ")
            self._set_pill_style("warn")
            self.pill.set_tooltip_text(caps.get("ryzenadj_error") or "")

    def _set_pill_style(self, style: str) -> None:
        for candidate in ("ok", "warn", "bad"):
            if candidate == style:
                self.pill.add_css_class(candidate)
            else:
                self.pill.remove_css_class(candidate)

    def _update_smu_status(self, caps: dict[str, Any]) -> None:
        if caps.get("ryzenadj"):
            self.hero_sub.set_label(
                "Pachet CPU + GPU + NPU. Limita este scrisă direct în SMU prin RyzenAdj."
            )
            self.smu_status.set_label(
                f"RyzenAdj activ · {caps.get('ryzenadj_path')} · "
                f"STAPM {caps.get('smu_watts')} W · Tctl {caps.get('smu_tctl')} °C"
            )
            self.smu_status.remove_css_class("hp-warning")
            self.smu_status.add_css_class("hp-ok")
            self.tctl.set_sensitive(True)
            self.co.set_sensitive(True)
            self.smu_note.set_label(
                "Curve Optimizer se aplică la fiecare apăsare Aplică. "
                "Dacă sistemul devine instabil, resetează la 0 sau repornește."
            )
        else:
            self.hero_sub.set_label(
                "RyzenAdj lipsește: slider-ul nu poate limita wații. Presetările aplică "
                "profilul firmware și plafoanele CPU/GPU."
            )
            error = caps.get("ryzenadj_error") or "RyzenAdj nu este disponibil."
            self.smu_status.set_label(error)
            self.smu_status.remove_css_class("hp-ok")
            self.smu_status.add_css_class("hp-warning")
            self.tctl.set_sensitive(False)
            self.co.set_sensitive(False)
            self.smu_note.set_label(
                "Fără RyzenAdj, limita în wați este aproximată prin profilul firmware "
                "și plafoanele CPU/GPU. Instalează RyzenAdj pentru control exact."
            )

    # ------------------------------------------------------------------
    # settings <-> controls
    # ------------------------------------------------------------------
    def _load_settings(self, settings: Settings) -> None:
        self._loading = True
        try:
            self.watts.set_value(settings.watts)
            self.hero.set_label(f"{settings.watts} W")
            self.profile.set_id(settings.platform_profile)
            cpu_max = settings.cpu_max_mhz or int(self.caps.get("cpu_max_mhz") or 0)
            self.cpu_slider.set_value(cpu_max)
            self.boost.set_active(settings.cpu_boost)
            self.epp.set_id(settings.cpu_epp)
            self.governor.set_id(settings.cpu_governor)
            self.dpm.set_id(settings.gpu_dpm)
            self.gpu_cap.set_active(settings.gpu_cap)
            self.gpu_slider.set_value(settings.gpu_max_mhz)
            self.gpu_slider.set_sensitive(
                bool(self.caps.get("od_available"))
                and bool(self.caps.get("od_overdrive"))
                and settings.gpu_cap
            )
            self.npu_switch.set_active(settings.npu_enabled)
            self.tctl.set_value(settings.tctl_limit_c)
            self.co.set_value(settings.curve_optimizer)
        finally:
            self._loading = False
        self._settings_shown = settings
        self._set_dirty(False)

    # ------------------------------------------------------------------
    # fan curve
    # ------------------------------------------------------------------
    def _load_fan(self, settings: FanSettings) -> None:
        self._loading = True
        try:
            mode = settings.mode if settings.mode in ("auto", "curve", "fixed") else "auto"
            self.fan_mode.set_id(mode)
            for spin, value in zip(self.fan_spins, settings.points):
                spin.set_value(value)
            self.fan_level.set_value(settings.level)
        finally:
            self._loading = False
        self._fan_settings = settings
        self._fan_dirty = False
        self.fan_hint.set_label("")
        self._update_fan_sensitivity()

    def _gather_fan(self) -> FanSettings:
        return FanSettings(
            mode=self.fan_mode.get_id() or "auto",
            points=[int(round(spin.get_value())) for spin in self.fan_spins],
            level=int(round(self.fan_level.get_value())),
        )

    def _on_fan_changed(self, _value: Any = None) -> None:
        if self._loading or self._offline:
            return
        self._fan_dirty = True
        self.fan_hint.set_label("Modificări neaplicate")
        self._update_fan_sensitivity()

    def _update_fan_sensitivity(self) -> None:
        mode = self.fan_mode.get_id()
        self.fan_curve_box.set_visible(mode == "curve")
        self.fan_level.set_visible(mode == "fixed")
        self.fan_apply.set_sensitive(
            self._fan_dirty and not self._fan_busy and not self._offline
        )

    def _update_fan_status(self, fan_data: dict[str, Any], caps: dict[str, Any]) -> None:
        if caps.get("fan_kind") != "ec":
            self.fan_status.set_label("Firmware (EC/BIOS)")
            self.fan_temp.set_label("fără PWM/EC")
            return
        current = fan_data.get("current") or {}
        parts = []
        for fan in current.get("fans") or []:
            rpm = fan.get("rpm")
            if rpm is not None:
                parts.append(f"{fan.get('name')} {rpm} RPM")
        self.fan_status.set_label("EC · " + (" · ".join(parts) if parts else "fără citiri"))
        temp = current.get("temp_c")
        self.fan_temp.set_label(f"{temp} °C" if temp is not None else "")

    def _apply_fan(self) -> None:
        if self._fan_busy or self._offline:
            return
        settings = self._gather_fan()
        self._fan_busy = True
        self.fan_apply.set_sensitive(False)
        self.fan_spinner.start()
        self.fan_hint.set_label("Se aplică…")
        threading.Thread(target=self._fan_worker, args=(settings,), daemon=True).start()

    def _fan_worker(self, settings: FanSettings) -> None:
        try:
            response = self.client.apply_fan(settings)
        except ClientError as exc:
            GLib.idle_add(self._fan_failed, str(exc))
            return
        GLib.idle_add(self._fan_done, response)

    def _fan_failed(self, message: str) -> bool:
        self._fan_busy = False
        self.fan_spinner.stop()
        self.fan_hint.set_label(message)
        self._toast(message)
        self._update_fan_sensitivity()
        return False

    def _fan_done(self, response: dict[str, Any]) -> bool:
        self._fan_busy = False
        self.fan_spinner.stop()
        result = response.get("fan_result") or {}
        if result.get("ok"):
            self.status = response
            self._apply_caps(response.get("caps") or {})
            self._load_fan(FanSettings.from_mapping(result.get("settings") or {}))
            self._update_fan_status(
                response.get("fan") or {}, response.get("caps") or {}
            )
            warnings = result.get("warnings") or []
            self.fan_hint.set_label(warnings[0] if warnings else "Aplicat.")
            self._toast(warnings[0] if warnings else "Curba ventilatorului a fost aplicată.")
        else:
            message = (result.get("errors") or ["Aplicarea curbei a eșuat."])[0]
            self.fan_hint.set_label(message)
            self._toast(message)
            self._update_fan_sensitivity()
        return False

    def _gather(self, *, auto_cpu: bool = True) -> Settings:
        cpu_value = int(round(self.cpu_slider.get_value()))
        caps_max = int(self.caps.get("cpu_max_mhz") or 0)
        # At the current ceiling there is no explicit cap: send 0 so the
        # daemon re-evaluates the limit after applying a new firmware profile
        # (low-power caps the CPU, balanced/performance unlock it).
        if auto_cpu and caps_max and cpu_value >= caps_max - 25:
            cpu_value = 0
        return Settings(
            watts=int(round(self.watts.get_value())),
            platform_profile=self.profile.get_id() or "",
            cpu_max_mhz=cpu_value,
            cpu_boost=self.boost.get_active(),
            cpu_epp=self.epp.get_id() or "",
            cpu_governor=self.governor.get_id() or "",
            gpu_dpm=self.dpm.get_id() or "auto",
            gpu_cap=self.gpu_cap.get_active(),
            gpu_min_mhz=int(self.caps.get("od_min_mhz") or 600),
            gpu_max_mhz=int(round(self.gpu_slider.get_value())),
            npu_enabled=self.npu_switch.get_active(),
            curve_optimizer=int(round(self.co.get_value())),
            tctl_limit_c=int(round(self.tctl.get_value())),
            autostart=self.autostart_switch.get_active(),
        )

    def _on_control_changed(self, _value: Any = None) -> None:
        if self._loading or self._offline:
            return
        if hasattr(self, "hero"):
            self.hero.set_label(f"{int(round(self.watts.get_value()))} W")
        self._set_dirty(True)

    def _on_gpu_cap_changed(self, active: bool) -> None:
        if not self._loading:
            self.gpu_slider.set_sensitive(
                active
                and bool(self.caps.get("od_available"))
                and bool(self.caps.get("od_overdrive"))
            )
        self._on_control_changed()

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        if dirty:
            self.result_label.set_label("Modificări neaplicate")
            self.apply_button.set_sensitive(not self._busy and not self._offline)
        else:
            if not self._busy:
                self.apply_button.set_sensitive(False)

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------
    def _apply(self) -> None:
        if self._busy or self._offline:
            return
        self._start_apply(self._gather())

    def _start_apply(self, settings: Settings) -> None:
        self._busy = True
        self.apply_button.set_sensitive(False)
        self.reset_button.set_sensitive(False)
        self.spinner.start()
        self.result_label.set_label("Se aplică…")
        threading.Thread(target=self._apply_worker, args=(settings,), daemon=True).start()

    def _apply_worker(self, settings: Settings) -> None:
        try:
            response = self.client.apply(settings)
        except ClientError as exc:
            GLib.idle_add(self._apply_failed, str(exc))
            return
        GLib.idle_add(self._apply_done, response)

    def _apply_failed(self, message: str) -> bool:
        self._busy = False
        self.spinner.stop()
        self.reset_button.set_sensitive(True)
        self.apply_button.set_sensitive(True)
        self.result_label.set_label(message)
        self._toast(message)
        return False

    def _apply_done(self, response: dict[str, Any]) -> bool:
        self._busy = False
        self.spinner.stop()
        self.reset_button.set_sensitive(True)
        result = response.get("result") or {}
        warnings = result.get("warnings") or []
        errors = result.get("errors") or []
        if result.get("ok"):
            self.status = response
            self._apply_caps(response.get("caps") or {})
            settings = Settings.from_mapping(result.get("settings") or response.get("settings") or {})
            self._load_settings(settings)
            if response.get("fan") and not self._fan_dirty:
                self._load_fan(
                    FanSettings.from_mapping((response.get("fan") or {}).get("settings") or {})
                )
                self._update_fan_status(response.get("fan") or {}, response.get("caps") or {})
            gpu_text = (
                f"{settings.gpu_max_mhz} MHz GPU"
                if settings.gpu_cap
                else "GPU auto"
            )
            message = (
                f"Aplicat: {settings.watts} W · {settings.cpu_max_mhz} MHz CPU · "
                f"{gpu_text} · {settings.platform_profile}"
            )
            if warnings:
                message = "Aplicat cu avertismente: " + warnings[0]
            self._toast(message)
            self.result_label.set_label(warnings[0] if warnings else "Aplicat.")
            self._force_poll()
        else:
            text = errors[0] if errors else "Aplicarea a eșuat."
            self.result_label.set_label(text)
            self._toast(text)
            self._set_dirty(True)
        return False

    def _on_preset(self, name: str) -> None:
        if self._busy or self._offline:
            return
        try:
            presets = self.client.presets()
        except ClientError as exc:
            self._toast(str(exc))
            return
        settings = presets.get(name)
        if settings is None:
            return
        self._start_apply(settings)

    def _on_reset(self) -> None:
        if self._busy or self._offline:
            return
        self._busy = True
        self.apply_button.set_sensitive(False)
        self.reset_button.set_sensitive(False)
        self.spinner.start()
        self.result_label.set_label("Se resetează…")

        def worker() -> None:
            try:
                response = self.client.reset()
            except ClientError as exc:
                GLib.idle_add(self._apply_failed, str(exc))
                return
            GLib.idle_add(self._apply_done, response)

        threading.Thread(target=worker, daemon=True).start()

    def _on_refresh(self, *_args: Any) -> None:
        def worker() -> None:
            try:
                self.client.refresh()
            except ClientError as exc:
                GLib.idle_add(self._toast_async, str(exc))
                return
            GLib.idle_add(self._toast_async, "Hardware rescadat.")
            self._force_poll()

        threading.Thread(target=worker, daemon=True).start()

    def _on_doctor(self, *_args: Any) -> None:
        def worker() -> None:
            try:
                checks = self.client.doctor().get("checks") or []
            except ClientError as exc:
                GLib.idle_add(self._show_doctor, [], str(exc))
                return
            GLib.idle_add(self._show_doctor, checks, None)

        threading.Thread(target=worker, daemon=True).start()

    def _show_doctor(self, checks: list[dict[str, str]], error: str | None) -> bool:
        if error:
            body = error
        else:
            symbols = {"ok": "✓", "warn": "!", "error": "✗"}
            lines = [
                f"[{symbols.get(check.get('status'), '?')}] {check.get('name')}: {check.get('detail')}"
                for check in checks
            ]
            body = "\n".join(lines) if lines else "Nicio verificare disponibilă."
        view = Gtk.TextView()
        view.set_editable(False)
        view.set_cursor_visible(False)
        view.set_monospace(True)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(body)
        view.set_margin_top(8)
        view.set_margin_bottom(8)
        view.set_margin_start(8)
        view.set_margin_end(8)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_min_content_height(340)
        scrolled.set_min_content_width(560)
        scrolled.set_child(view)
        dialog = Adw.AlertDialog(heading="Diagnostic", body="")
        dialog.add_response("close", "Închide")
        dialog.set_extra_child(scrolled)
        dialog.present(self)
        return False

    def _on_about(self, *_args: Any) -> None:
        dialog = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=APP_VERSION,
            developer_name="Solitarium",
            comments="Controlul puterii pentru mini-PC-uri cu AMD Ryzen AI Max (Strix Halo).",
            license_type=Gtk.License.MIT_X11,
        )
        dialog.present(self)

    def _toast(self, message: str) -> None:
        self.toasts.dismiss_all()
        toast = Adw.Toast(title=message)
        toast.set_timeout(5)
        self.toasts.add_toast(toast)

    def _toast_async(self, message: str) -> bool:
        self._toast(message)
        return False

    def _on_autostart_changed(self, active: bool) -> None:
        if self._loading or self._offline:
            return

        def worker() -> None:
            try:
                self.client.set_autostart(active)
            except ClientError as exc:
                GLib.idle_add(self._toast_async, str(exc))
            else:
                GLib.idle_add(
                    self._toast_async,
                    "Profilul va fi reaplicat la pornire." if active else "Reaplicarea la pornire este oprită.",
                )

        threading.Thread(target=worker, daemon=True).start()

    def close_request(self) -> bool:  # pragma: no cover - GTK callback
        if self._poll_source is not None:
            GLib.source_remove(self._poll_source)
            self._poll_source = None
        return False


class GorgonHaloPowerApp(Adw.Application):
    def __init__(
        self,
        socket_path: str | None = None,
        screenshot: str | None = None,
        screenshot_full: bool = False,
        no_tray: bool = False,
    ) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self.client = Client(socket_path)
        self.window: GorgonHaloPowerWindow | None = None
        self.screenshot = screenshot
        self.screenshot_full = screenshot_full
        self.screenshot_scroll = -1.0
        self.no_tray = no_tray
        self._capture_scheduled = False
        self._capture_attempts = 0
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", self._on_quit)
        self.add_action(quit_action)

    def _on_quit(self, *_args: Any) -> None:
        self.quit()

    def do_startup(self) -> None:  # type: ignore[override]
        Adw.Application.do_startup(self)
        if not self.no_tray:
            try:
                ensure_tray()
            except Exception:
                pass

    def do_activate(self) -> None:  # type: ignore[override]
        if self.window is None:
            self.window = GorgonHaloPowerWindow(self, self.client)
        self.window.present()
        if self.screenshot:
            GLib.timeout_add(2200, self._capture_screenshot)

    def _capture_screenshot(self) -> bool:
        if self.window is None or not self.screenshot or self._capture_scheduled:
            return False
        self._capture_scheduled = True
        adjustment = self.window.scrolled.get_vadjustment()
        scroll = max(0.0, self.screenshot_scroll)
        adjustment.set_value(adjustment.get_upper() * scroll)
        GLib.timeout_add(250, self._capture_now)
        return False

    def _capture_now(self) -> bool:
        if self.window is None or not self.screenshot:
            return False
        target = self.window.content if self.screenshot_full else self.window
        width = target.get_width()
        height = target.get_height()
        if width < 2 or height < 2:
            self._capture_attempts += 1
            if self._capture_attempts < 20:
                return True
            print("screenshot: fereastra nu are dimensiuni", file=sys.stderr)
            self.quit()
            return False
        paintable = Gtk.WidgetPaintable.new(target)
        snapshot = Gtk.Snapshot.new()
        paintable.snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is None:
            self._capture_attempts += 1
            if self._capture_attempts < 20:
                return True
            print("screenshot: nod GSK gol", file=sys.stderr)
            self.quit()
            return False
        renderer = Gsk.CairoRenderer.new()
        renderer.realize()
        try:
            texture = renderer.render_texture(node)
            texture.save_to_png(self.screenshot)
            print(f"screenshot: {self.screenshot}")
        except Exception as exc:
            print(f"screenshot: {exc}", file=sys.stderr)
        finally:
            renderer.unrealize()
        self.quit()
        return False

    def do_shutdown(self) -> None:  # type: ignore[override]
        if self.window and self.window._poll_source is not None:
            GLib.source_remove(self.window._poll_source)
            self.window._poll_source = None
        Adw.Application.do_shutdown(self)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gorgonhalopower", description="Gorgon Halo Power GUI")
    parser.add_argument("--socket", default=None, help="socket alternativ al daemonului")
    parser.add_argument("--screenshot", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--screenshot-full", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--screenshot-scroll", type=float, default=-1.0, help=argparse.SUPPRESS)
    parser.add_argument("--no-tray", action="store_true", help="nu porni iconița din bara de sus")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    args, _ = parser.parse_known_args(argv)
    app = GorgonHaloPowerApp(
        args.socket,
        args.screenshot,
        args.screenshot_full,
        no_tray=args.no_tray or bool(args.screenshot),
    )
    app.screenshot_scroll = min(1.0, max(-1.0, args.screenshot_scroll))
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    sys.exit(main())
