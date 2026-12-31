"""Denkstufen: wie viel ein Modell vor der Antwort überlegt. Seine eigenen Stufen stehen nur in der Chat-Vorlage der
GGUF-Datei – detect() findet sie, indem es die Vorlage probeweise ausfüllen lässt. Kennt das Modell keine, begrenzt
Monhip das Überlegen. Der Regler dazu: widgets.LevelSlider."""

import re
from typing import NamedTuple

from i18n import count, tr

EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")  # Werte für reasoning_effort, aufsteigend
LIMITS = ("short", "normal", "open")  # Stufen von Monhip für Modelle ohne eigene
OFF = ("off", "none")  # Denken aus: über den Schalter enable_thinking bzw. über reasoning_effort
# So viele Tokens darf das Modell höchstens überlegen; fehlt eine Stufe: zwei Drittel von max_tokens
BUDGET = {"short": 1024, "minimal": 1024, "low": 2048, "normal": 8192, "medium": 8192, "high": 8192}
NO_THINKING = {"chat_template_kwargs": {"enable_thinking": False}}
THINK_END = "\n\nGenug überlegt – jetzt kommt die Antwort.\n"
_THINKS = re.compile(r"</?think|\[THINK\]|thinking|reasoning_content|<\|channel\|>")


class Thinking(NamedTuple):
    """Stufen eines Modells, aufsteigend (leer: es denkt nicht), und die Vorgabe des Modells."""
    levels: tuple[str, ...] = ()
    default: str = "normal"

    @property
    def own(self) -> bool:
        """Eigene Stufen? Sie stehen am Anfang des Prompts: Nach dem Umstellen liest das Modell den Chat neu ein."""
        return any(level in EFFORTS[1:] for level in self.levels)


UNKNOWN = Thinking(("off", *LIMITS))  # nicht zu erkennen, z. B. bei einer älteren Rechenstation


def detect(render, template: str) -> Thinking:
    """render(**Zusätze zur Anfrage) → ausgefüllte Vorlage oder None, wenn sie die Zusätze ablehnt."""
    base = render()
    if base is None or render() != base:  # mit Uhrzeit o. Ä. nicht vergleichbar
        return UNKNOWN
    off, nonsense = render(**NO_THINKING), render(reasoning_effort="?")
    texts = {effort: render(reasoning_effort=effort) for effort in EFFORTS}
    own, default, switch = [], "", ["off"] if off not in (None, base) else []
    if nonsense not in (None, base):  # reicht jeden Text durch und nennt seine Stufen nicht (gpt-oss): die üblichen
        own = ["low", "medium", "high"]
        default = next((effort for effort in own if texts[effort] == base), "medium")
    else:
        seen = {None, off} - {base}
        for effort in EFFORTS[1:]:
            text = texts[effort]
            if text in seen or text == nonsense:  # abgelehnt, doppelt oder wie ein unbekannter Wert übergangen
                continue
            seen.add(text)
            own.append(effort)
            if text == base:
                default = effort
        if not switch and texts["none"] not in (None, base):
            switch = ["none"]
        if own and not default and re.search(r"</think[^>]*>\s*$", base):  # denkt ohne Angabe nicht
            switch, default = ["off"], "off"
        elif own and not default:  # die Vorgabe hat keinen Namen
            default = "normal"
            own.insert(sum(effort in EFFORTS[:4] for effort in own), default)
    if len(own) > 1:
        return Thinking((*switch, *own), default)
    return Thinking((*switch, *LIMITS)) if switch or _THINKS.search(template) else Thinking()


def params(level: str, max_tokens: int) -> dict:
    """Zusätze zur Anfrage. Ein Drittel von max_tokens bleibt für die Antwort, außer bei „unbegrenzt“."""
    if level == "off":
        return dict(NO_THINKING)
    out = {"reasoning_control": True}  # erlaubt backend.end_thinking
    if level in EFFORTS or level == "short":  # „kurz“: damit es sich selbst kurz fasst, statt an der Grenze abzubrechen
        out["reasoning_effort"] = "low" if level == "short" else level
    budget = BUDGET.get(level, max_tokens)
    if max_tokens > 0:
        budget = min(budget, max_tokens * 2 // 3)
    if budget > 0 and level not in ("none", "open"):
        out.update(thinking_budget_tokens=budget, reasoning_budget_message=THINK_END)
    return out


# ---------------------------------------------------------------- Gewählte Stufe

def chosen(cfg: dict, thinking: Thinking) -> str:
    """Die Wahl gilt für alle Modelle mit denselben Stufen; ohne Wahl die Vorgabe des Modells."""
    levels, saved = thinking.levels, cfg.get("think_levels")
    level = saved.get(" ".join(levels)) if isinstance(saved, dict) else None
    if level in levels:
        return level
    thinks = [level for level in levels if level not in OFF]
    # so stand es bis v0.1.0 in den Einstellungen
    old = {"off": levels[:1], "short": thinks[:1], "none": thinks[-1:]}.get(cfg.get("think_limit"))
    return old[0] if old else thinking.default


def remember(cfg: dict, thinking: Thinking, level: str):
    saved = cfg.get("think_levels")
    cfg["think_levels"] = {**(saved if isinstance(saved, dict) else {}), " ".join(thinking.levels): level}


def label(level: str) -> str:
    text = {"off": tr('aus'), "none": tr('aus'), "short": tr('kurz'), "normal": tr('normal'), "open": tr('unbegrenzt'),
            "minimal": tr('minimal'), "low": tr('niedrig'), "medium": tr('mittel'), "high": tr('hoch'),
            "xhigh": tr('sehr hoch'), "max": tr('maximal')}[level]
    return text[:1].upper() + text[1:]


def hint(level: str, own: bool) -> str:
    """Erklärung einer Stufe am Regler."""
    if level in OFF:
        text = tr('Das Modell antwortet, ohne vorher zu überlegen.')
    elif level in EFFORTS:
        text = tr('Denkstufe „{0}“ des Modells', level)
    elif level == "open":
        text = tr('Das Modell überlegt, so lange es will.')
    else:
        text = tr('Das Modell überlegt höchstens {0} Tokens lang.', count(BUDGET[level]))
    return text + "\n" + tr('Nach dem Umstellen liest es den Chat einmal neu ein.') if own else text


# ---------------------------------------------------------------- Rechenstation

def to_info(thinking: Thinking) -> dict:
    return {"stufen": list(thinking.levels), "stufe": thinking.default}


def from_info(info: dict) -> Thinking:
    """Stufen des Modells auf einer Rechenstation; bis v0.1.0 nannte sie keine."""
    if not isinstance(info.get("stufen"), list):
        return UNKNOWN
    known = tuple(dict.fromkeys(level for level in info["stufen"] if level in ("off", *EFFORTS, *LIMITS)))
    return Thinking(known, info["stufe"] if info.get("stufe") in known else (known or ("normal",))[-1])
