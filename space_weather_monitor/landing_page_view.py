from __future__ import annotations

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from .appearance import AppearanceState
from .landing_page import LandingPageState


def _base_css(appearance: AppearanceState) -> bytes:
    template = b"""
window { background-color: @WINDOW@; color: @FOREGROUND@; }
label { color: @FOREGROUND@; }
.landing-root { background-color: @WINDOW@; }
.landing-content { padding: 16px; }
.landing-header { padding: 2px 2px 8px 2px; }
.app-identity { font-size: 24px; font-weight: bold; }
.dim { color: @SECONDARY@; }
.card {
  background-color: @CARD@;
  border: 1px solid @BORDER@;
  border-radius: 10px;
  padding: 16px;
}
.card-title { color: @SECONDARY@; font-weight: bold; }
.hero-card { padding: 20px; }
.hero-authority { color: @FOREGROUND@; font-weight: bold; }
.hero-value { color: @FOREGROUND@; font-size: 56px; font-weight: bold; }
.hero-scale { color: @FOREGROUND@; font-size: 19px; font-weight: bold; }
.hero-detail { color: @FOREGROUND@; }
.hold-badge {
  background-color: @INSET@;
  border: 1px solid @BORDER@;
  border-radius: 6px;
  padding: 8px;
  color: @FOREGROUND@;
  font-weight: bold;
}
.hold-g1 { border-color: #facc15; }
.hold-g2 { border-color: #fb923c; }
.hold-g3 { border-color: #f87171; }
.hold-g4 { border-color: #e879f9; }
.hold-g5 { border-color: #c084fc; }
.summary-cell {
  background-color: @INSET@;
  border-radius: 7px;
  padding: 11px;
}
.summary-heading { color: @SECONDARY@; font-size: 12px; font-weight: bold; }
.summary-value { color: @FOREGROUND@; }
.future-context { color: @FOCUS@; font-weight: bold; }
.health-footer { padding: 2px 4px; font-weight: bold; }
.health-current { color: #8fd19e; }
.health-partial { color: #ffd166; }
.health-degraded { color: #f0b86e; }
.health-stale, .health-offline { color: #ff7b7b; }
.landing-controls {
  background-color: @WINDOW@;
  border-top: 1px solid @BORDER@;
  padding: 10px 14px 12px 14px;
}
button:focus, combobox:focus, entry:focus, spinbutton:focus {
  border-color: @FOCUS@;
}
.section-title { font-weight: bold; }
.status-calm { color: #8fd19e; font-weight: bold; }
.status-active { color: #ffd166; font-weight: bold; }
.status-storm { color: #ff8c69; font-weight: bold; }
.status-error { color: #ff6b6b; font-weight: bold; }
.status-fallback { color: #f0b86e; font-weight: bold; }
"""
    replacements = {
        b"@WINDOW@": appearance.window_background,
        b"@CARD@": appearance.card_background,
        b"@INSET@": appearance.inset_background,
        b"@FOREGROUND@": appearance.foreground,
        b"@SECONDARY@": appearance.secondary_foreground,
        b"@BORDER@": appearance.border,
        b"@FOCUS@": appearance.focus_accent,
    }
    for token, value in replacements.items():
        template = template.replace(token, value.encode("ascii"))
    return template


_HOLD_CLASSES = (
    "hold-g1",
    "hold-g2",
    "hold-g3",
    "hold-g4",
    "hold-g5",
    "hold-non-g",
)

_HEALTH_CLASSES = (
    "health-current",
    "health-partial",
    "health-degraded",
    "health-stale",
    "health-offline",
)


class LandingPageView:
    """GTK card view for an already-resolved immutable landing-page state."""

    def __init__(
        self,
        screen: Gdk.Screen | None = None,
        appearance_state: AppearanceState | None = None,
    ) -> None:
        self._screen = screen or Gdk.Screen.get_default()
        self._base_provider = Gtk.CssProvider()
        self._hero_provider = Gtk.CssProvider()
        self._hero_css_key: tuple[str, AppearanceState] | None = None
        self._hero_primary_color: str | None = None
        self._appearance_state: AppearanceState | None = None
        if self._screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                self._screen,
                self._base_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )
            Gtk.StyleContext.add_provider_for_screen(
                self._screen,
                self._hero_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.root.get_style_context().add_class("landing-root")
        self.root.set_hexpand(True)
        self.root.set_vexpand(True)

        self.scrollable_content = Gtk.ScrolledWindow()
        self.scrollable_content.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC,
        )
        self.scrollable_content.set_hexpand(True)
        self.scrollable_content.set_vexpand(True)
        self.root.pack_start(self.scrollable_content, True, True, 0)

        viewport = Gtk.Viewport.new(None, None)
        viewport.set_shadow_type(Gtk.ShadowType.NONE)
        self.scrollable_content.add(viewport)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.get_style_context().add_class("landing-content")
        content.set_hexpand(True)
        viewport.add(content)

        self._build_header(content)
        self._build_hero_card(content)
        self._build_decision_card(content)
        self._build_official_card(content)
        self._build_health_footer(content)
        self._build_controls()
        if appearance_state is None:
            raise TypeError("LandingPageView requires AppearanceState")
        self.set_appearance(appearance_state)

    @staticmethod
    def _label(text: str = "", *, style: str | None = None) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0, yalign=0)
        label.set_line_wrap(True)
        label.set_selectable(False)
        if style is not None:
            label.get_style_context().add_class(style)
        return label

    def _build_header(self, content: Gtk.Box) -> None:
        self.header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.header.get_style_context().add_class("landing-header")
        identity = self._label("Kp Index", style="app-identity")
        self.header.pack_start(identity, True, True, 0)
        self.header_context = self._label("Connecting", style="dim")
        self.header_context.set_xalign(1)
        self.header.pack_end(self.header_context, False, False, 0)
        content.pack_start(self.header, False, False, 0)

    def _build_hero_card(self, content: Gtk.Box) -> None:
        self.hero_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.hero_card.set_name("landing-hero-card")
        self.hero_card.get_style_context().add_class("card")
        self.hero_card.get_style_context().add_class("hero-card")
        self.hero_authority = self._label(
            "OPERATIONAL PLANETARY Kp",
            style="hero-authority",
        )
        self.hero_value = self._label("Kp —", style="hero-value")
        self.hero_scale = self._label("Unavailable", style="hero-scale")
        self.hero_interval = self._label(
            "No usable operational Kp",
            style="hero-detail",
        )
        self.hero_qualification = self._label(
            "Waiting for the first NOAA refresh",
            style="hero-detail",
        )
        self.hold_badge = self._label(
            "NO OPERATIONAL HOLD",
            style="hold-badge",
        )
        for widget in (
            self.hero_authority,
            self.hero_value,
            self.hero_scale,
            self.hero_interval,
            self.hero_qualification,
            self.hold_badge,
        ):
            self.hero_card.pack_start(widget, False, False, 0)
        content.pack_start(self.hero_card, False, False, 0)

    def _summary_cell(self, heading: str) -> tuple[Gtk.Box, Gtk.Label]:
        cell = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        cell.get_style_context().add_class("summary-cell")
        heading_label = self._label(heading, style="summary-heading")
        value_label = self._label("Unavailable", style="summary-value")
        cell.pack_start(heading_label, False, False, 0)
        cell.pack_start(value_label, False, False, 0)
        return cell, value_label

    def _build_decision_card(self, content: Gtk.Box) -> None:
        self.decision_context_card = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
        )
        self.decision_context_card.get_style_context().add_class("card")
        self.decision_context_card.pack_start(
            self._label("Decision context", style="card-title"),
            False,
            False,
            0,
        )
        grid = Gtk.Grid(column_spacing=10, row_spacing=10)
        grid.set_column_homogeneous(True)
        self.developing_minute_cell, self.developing_minute_value = (
            self._summary_cell("DEVELOPING 1-MINUTE ESTIMATE")
        )
        self.completed_observation_cell, self.completed_observation_value = (
            self._summary_cell("LATEST COMPLETED OBSERVATION")
        )
        self.active_warning_cell, self.active_warning_value = self._summary_cell(
            "STRONGEST ACTIVE WARNING"
        )
        self.forecast_maximum_cell, self.forecast_maximum_value = self._summary_cell(
            "NEXT 24-HOUR FORECAST MAXIMUM"
        )
        grid.attach(self.developing_minute_cell, 0, 0, 1, 1)
        grid.attach(self.completed_observation_cell, 1, 0, 1, 1)
        grid.attach(self.active_warning_cell, 0, 1, 1, 1)
        grid.attach(self.forecast_maximum_cell, 1, 1, 1, 1)
        self.decision_context_card.pack_start(grid, False, False, 0)
        content.pack_start(self.decision_context_card, False, False, 0)

    def _build_official_card(self, content: Gtk.Box) -> None:
        self.official_context_card = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=7,
        )
        self.official_context_card.get_style_context().add_class("card")
        self.official_context_title = self._label(
            "Official context",
            style="card-title",
        )
        self.official_context_kind = self._label(
            "OFFICIAL CONTEXT UNAVAILABLE",
            style="future-context",
        )
        self.official_context_value = self._label(
            "No current geomagnetic message was available.",
            style="summary-value",
        )
        self.official_context_card.pack_start(
            self.official_context_title,
            False,
            False,
            0,
        )
        self.official_context_card.pack_start(
            self.official_context_kind,
            False,
            False,
            0,
        )
        self.official_context_card.pack_start(
            self.official_context_value,
            False,
            False,
            0,
        )
        content.pack_start(self.official_context_card, False, False, 0)

    def _build_health_footer(self, content: Gtk.Box) -> None:
        self.health_footer = self._label(
            "OFFLINE · waiting for first check",
            style="health-footer",
        )
        self.health_footer.get_style_context().add_class("health-offline")
        content.pack_start(self.health_footer, False, False, 0)

    def _build_controls(self) -> None:
        self.controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.controls.get_style_context().add_class("landing-controls")
        self.refresh_button = Gtk.Button(label="Refresh")
        self.details_button = Gtk.Button(label="Details")
        self.settings_button = Gtk.Button(label="Settings")
        self.mute_button = Gtk.Button(label="Mute 1 hour")
        self.test_button = Gtk.MenuButton(label="Test")
        for button in (
            self.refresh_button,
            self.details_button,
            self.settings_button,
            self.mute_button,
        ):
            self.controls.pack_start(button, False, False, 0)

        menu = Gtk.Menu()
        self.notification_test_item = Gtk.MenuItem(label="Desktop notification")
        self.speech_test_item = Gtk.MenuItem(label="Speech")
        menu.append(self.notification_test_item)
        menu.append(self.speech_test_item)
        menu.show_all()
        self.test_button.set_popup(menu)
        self.controls.pack_end(self.test_button, False, False, 0)
        self.root.pack_end(self.controls, False, False, 0)

    @staticmethod
    def _with_detail(unavailable: str, detail: str | None) -> str:
        return f"{unavailable}\n{detail}" if detail else unavailable

    @staticmethod
    def _replace_classes(
        widget: Gtk.Widget,
        known_classes: tuple[str, ...],
        selected: str,
    ) -> None:
        context = widget.get_style_context()
        for class_name in known_classes:
            context.remove_class(class_name)
        context.add_class(selected)

    @staticmethod
    def _blend_with_neutral(
        color: str,
        neutral: str,
        neutral_ratio: float,
    ) -> str:
        source = tuple(int(color[index : index + 2], 16) for index in (1, 3, 5))
        neutral_channels = tuple(
            int(neutral[index : index + 2], 16) for index in (1, 3, 5)
        )
        mixed = tuple(
            round(channel * (1.0 - neutral_ratio) + dark * neutral_ratio)
            for channel, dark in zip(source, neutral_channels)
        )
        return "#{:02x}{:02x}{:02x}".format(*mixed)

    def _update_hero_treatment(self, primary_color: str | None) -> None:
        appearance = self._appearance_state
        if appearance is None:
            return
        self._hero_primary_color = primary_color
        color = primary_color or appearance.border
        css_key = (color.lower(), appearance)
        if css_key == self._hero_css_key:
            return
        self._hero_css_key = css_key
        if appearance.reduced_visual_effects:
            flat = self._blend_with_neutral(
                color,
                appearance.hero_neutral,
                appearance.hero_flat_blend_ratio,
            )
            surface = f"background-color: {flat}; background-image: none;"
        else:
            first = self._blend_with_neutral(
                color,
                appearance.hero_neutral,
                appearance.hero_blend_ratio_start,
            )
            second = self._blend_with_neutral(
                color,
                appearance.hero_neutral,
                appearance.hero_blend_ratio_end,
            )
            surface = f"background-image: linear-gradient(135deg, {first}, {second});"
        css = (
            "#landing-hero-card {"
            f"{surface}"
            f"border-left: 5px solid {color};"
            "}"
        )
        self._hero_provider.load_from_data(css.encode("ascii"))

    @property
    def appearance_state(self) -> AppearanceState:
        if self._appearance_state is None:
            raise RuntimeError("appearance state has not been initialized")
        return self._appearance_state

    def set_appearance(self, appearance_state: AppearanceState) -> None:
        if not isinstance(appearance_state, AppearanceState):
            raise TypeError("LandingPageView.set_appearance requires AppearanceState")
        if appearance_state == self._appearance_state:
            return
        self._appearance_state = appearance_state
        self._base_provider.load_from_data(_base_css(appearance_state))
        self._hero_css_key = None
        self._update_hero_treatment(self._hero_primary_color)

    def render(self, state: LandingPageState) -> None:
        if not isinstance(state, LandingPageState):
            raise TypeError("LandingPageView.render requires LandingPageState")

        hero = state.hero
        self.hero_authority.set_text(hero.authority_label)
        self.hero_value.set_text(f"Kp {hero.value_text}")
        self.hero_scale.set_text(hero.g_label)
        self.hero_interval.set_text(hero.interval_text)
        qualifications: list[str] = []
        if not hero.available:
            qualifications.append("Unavailable · no usable operational Kp")
        if hero.provisional:
            qualifications.append(
                "PROVISIONAL TREND ONLY · does not drive threshold alerts"
            )
        if hero.stale:
            qualifications.append("STALE PRIMARY AUTHORITY")
        if hero.source_warning:
            qualifications.append(hero.source_warning)
        if not qualifications:
            qualifications.append("Operational primary value")
        self.hero_qualification.set_text(" · ".join(qualifications))
        self._update_hero_treatment(
            hero.primary_color if hero.available else None
        )

        hold = state.operational_hold
        if hold.active:
            held_value = (
                f"Kp class {hold.kp_class}" if hold.kp_class is not None else "Kp unavailable"
            )
            held_scale = hold.g_label or "G scale unavailable"
            stronger = " · STRONGER THAN PRIMARY" if hold.exceeds_hero_class else ""
            reason = hold.reason or "Hold reason unavailable"
            self.hold_badge.set_text(
                f"OPERATIONAL ALERT HELD · {held_value} · {held_scale}{stronger}\n{reason}"
            )
            hold_class = (
                f"hold-g{hold.g_level}"
                if hold.g_level is not None and 1 <= hold.g_level <= 5
                else "hold-non-g"
            )
        else:
            self.hold_badge.set_text("NO OPERATIONAL HOLD")
            hold_class = "hold-non-g"
        self._replace_classes(self.hold_badge, _HOLD_CLASSES, hold_class)

        minute = state.developing_minute
        if minute.available:
            minute_text = (
                f"Kp {minute.value_text}\n{minute.timestamp_text} · {minute.age_text}"
            )
            if minute.source_warning:
                minute_text += f"\n{minute.source_warning}"
        else:
            minute_text = self._with_detail("Unavailable", minute.detail)
        self.developing_minute_value.set_text(minute_text)

        observed = state.completed_observation
        if observed.available:
            observed_text = (
                f"Kp {observed.value_text} · {observed.g_label}\n"
                f"{observed.interval_text}"
            )
        else:
            observed_text = self._with_detail("Unavailable", observed.detail)
        self.completed_observation_value.set_text(observed_text)

        warning = state.active_warning
        if warning.available:
            threshold = (
                f"Kp {warning.threshold_kp}"
                if warning.threshold_kp is not None
                else "Kp threshold unavailable"
            )
            warning_text = (
                f"{threshold} · {warning.noaa_scale or 'G scale unavailable'}\n"
                f"{warning.validity_text}"
            )
        elif warning.detail:
            warning_text = self._with_detail("Unknown · alerts unavailable", warning.detail)
        else:
            warning_text = "None active"
        self.active_warning_value.set_text(warning_text)

        forecast = state.forecast_maximum
        if forecast.available:
            forecast_text = (
                f"Kp {forecast.value_text} · {forecast.g_label}\n"
                f"{forecast.forecast_text} · future forecast"
            )
        elif forecast.detail:
            forecast_text = self._with_detail("Unavailable", forecast.detail)
        else:
            forecast_text = "No future forecast points"
        self.forecast_maximum_value.set_text(forecast_text)

        watch = state.current_watch
        official = state.official_message
        if watch.available:
            self.official_context_kind.set_text("FUTURE CONTEXT · NOAA WATCH")
            self.official_context_value.set_text(
                f"{watch.headline or 'Watch headline unavailable'}\n"
                f"{watch.noaa_scale or 'Scale unavailable'} · {watch.validity_text}"
            )
        elif official.available:
            self.official_context_kind.set_text(
                "LATEST OFFICIAL GEOMAGNETIC MESSAGE"
            )
            scale = f" · {official.noaa_scale}" if official.noaa_scale else ""
            self.official_context_value.set_text(
                f"{official.headline or 'Headline unavailable'}{scale}\n"
                f"Issued {official.issue_time_text} · "
                f"{official.product_id or 'product ID unavailable'}"
            )
        else:
            self.official_context_kind.set_text("OFFICIAL CONTEXT UNAVAILABLE")
            detail = watch.detail or official.detail
            self.official_context_value.set_text(
                self._with_detail(
                    "No current or upcoming watch and no official message available.",
                    detail,
                )
            )

        health = state.data_health
        self.header_context.set_text(health.text)
        self.health_footer.set_text(health.text)
        self.health_footer.set_tooltip_text(health.tooltip)
        self._replace_classes(
            self.health_footer,
            _HEALTH_CLASSES,
            f"health-{health.code.lower()}",
        )

    def set_refresh_in_progress(self, in_progress: bool) -> None:
        self.refresh_button.set_label("Refreshing…" if in_progress else "Refresh")
        self.refresh_button.set_sensitive(not in_progress)

    def set_mute_label(self, label: str) -> None:
        self.mute_button.set_label(label)
