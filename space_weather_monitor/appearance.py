from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


APPEARANCE_PALETTE_KEY = "appearance_palette"
HERO_GRADIENT_STRENGTH_KEY = "hero_gradient_strength"
REDUCED_VISUAL_EFFECTS_KEY = "reduced_visual_effects"

PALETTE_CHOICES = (
    ("operational", "Operational"),
    ("high_contrast", "High contrast"),
    ("low_light", "Low light"),
)
GRADIENT_CHOICES = (
    ("subtle", "Subtle"),
    ("standard", "Standard"),
    ("strong", "Strong"),
)

ALLOWED_PALETTES = frozenset(value for value, _label in PALETTE_CHOICES)
ALLOWED_GRADIENT_STRENGTHS = frozenset(
    value for value, _label in GRADIENT_CHOICES
)


@dataclass(frozen=True)
class AppearanceState:
    palette: str
    gradient_strength: str
    reduced_visual_effects: bool
    window_background: str
    card_background: str
    inset_background: str
    foreground: str
    secondary_foreground: str
    border: str
    focus_accent: str
    hero_neutral: str
    hero_blend_ratio_start: float
    hero_blend_ratio_end: float
    hero_flat_blend_ratio: float


_PALETTES = {
    "operational": {
        "window_background": "#20242b",
        "card_background": "#2a3039",
        "inset_background": "#242a32",
        "foreground": "#f2f2f2",
        "secondary_foreground": "#b7bdc8",
        "border": "#3b4350",
        "focus_accent": "#9dd7ff",
        "hero_neutral": "#151922",
    },
    "high_contrast": {
        "window_background": "#11151b",
        "card_background": "#1b222c",
        "inset_background": "#141a22",
        "foreground": "#ffffff",
        "secondary_foreground": "#d7dee8",
        "border": "#68768a",
        "focus_accent": "#77c7ff",
        "hero_neutral": "#0f141c",
    },
    "low_light": {
        "window_background": "#101318",
        "card_background": "#171b22",
        "inset_background": "#12161c",
        "foreground": "#e6e9ed",
        "secondary_foreground": "#a2a8b2",
        "border": "#2b323d",
        "focus_accent": "#6fa1bd",
        "hero_neutral": "#11151b",
    },
}

_GRADIENT_RATIOS = {
    "subtle": (0.80, 0.90),
    "standard": (0.68, 0.84),
    "strong": (0.52, 0.72),
}


def build_appearance_state(config: Mapping[str, Any]) -> AppearanceState:
    """Resolve bounded presentation constants without side effects."""
    palette = config.get(APPEARANCE_PALETTE_KEY, "operational")
    if not isinstance(palette, str) or palette not in ALLOWED_PALETTES:
        palette = "operational"

    gradient = config.get(HERO_GRADIENT_STRENGTH_KEY, "standard")
    if not isinstance(gradient, str) or gradient not in ALLOWED_GRADIENT_STRENGTHS:
        gradient = "standard"

    reduced = config.get(REDUCED_VISUAL_EFFECTS_KEY, False)
    if type(reduced) is not bool:
        reduced = False

    colors = _PALETTES[palette]
    start_ratio, end_ratio = _GRADIENT_RATIOS[gradient]
    return AppearanceState(
        palette=palette,
        gradient_strength=gradient,
        reduced_visual_effects=reduced,
        window_background=colors["window_background"],
        card_background=colors["card_background"],
        inset_background=colors["inset_background"],
        foreground=colors["foreground"],
        secondary_foreground=colors["secondary_foreground"],
        border=colors["border"],
        focus_accent=colors["focus_accent"],
        hero_neutral=colors["hero_neutral"],
        hero_blend_ratio_start=start_ratio,
        hero_blend_ratio_end=end_ratio,
        hero_flat_blend_ratio=0.76,
    )
