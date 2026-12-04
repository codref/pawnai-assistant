"""Core intents: greeting, generic cancel/stop, unknown. Always enabled."""

from __future__ import annotations

import re
from typing import Any, Optional

from pawn_assistant.commands.base import SLOT_STR, UNKNOWN, Command, CommandContext, intent
from pawn_assistant.commands.text import FastMatch, normalize, strip_fillers
from pawn_assistant.lang import AUTO, lang_name, resolve_alias

# "parla in inglese", "passa all'inglese", "speak English", "parle français", "sprich Deutsch"
_LANG_LOCK_RE = re.compile(
    r"^(?:(?:puoi |potresti |possiamo |can you |could you |let s |lets |please )?"
    r"(?:parla|parlami|parlare|parliamo|rispondi|rispondimi|rispondere|passa|passiamo|usa|lingua|"
    r"speak|talk|reply|answer|switch|use|"
    r"language|parle|parlez|reponds|sprich|antworte|habla|responde)"
    r"(?: (?:in|a|al|all|allo|alla|to me in|to|en|auf|em|en el))?(?: l)?) (?P<lang>\w+)$"
)
# "lingua automatica", "auto language", "rileva la lingua", "detect the language"
_LANG_AUTO_RE = re.compile(
    r"^(?:(?:lingua|language|langue|sprache|idioma)(?: in)? auto\w*|auto\w* (?:language|lingua|langue)|"
    r"(?:rileva|riconosci) (?:la )?lingua(?: da solo)?|detect (?:the )?language(?: automatically)?)$"
)

# Confirmation per language, said in the language just locked (not reworded).
_LOCKED = {
    "it": "Va bene, parlo italiano.",
    "en": "Okay, speaking English.",
    "fr": "D'accord, je parle français.",
    "de": "Okay, ich spreche Deutsch.",
    "es": "Vale, hablo español.",
    "pt": "Certo, falo português.",
}


def match_language(norm: str) -> Optional[FastMatch]:
    """``language.set`` from normalised text: a language name, or ``auto``."""
    if _LANG_AUTO_RE.match(norm):
        return FastMatch("language.set", {"language": AUTO}, 1.0)
    m = _LANG_LOCK_RE.match(norm)
    if m is None:
        return None
    code = resolve_alias(m.group("lang"))
    if code is None:
        return None
    return FastMatch("language.set", {"language": code}, 1.0)


class CoreCommand(Command):
    name = "core"
    title = "Core"
    description = "Greeting, generic stop/cancel and the fallback reply."
    core = True
    order = 90  # after the feature commands: keeps the prompt order stable

    phrasing = {
        "it": {
            "cancel": (
                ("annulla il timer", "Timer annullato.", "complice", "pomeriggio", "Timer annullato, facciamo finta di niente."),
                ("ferma tutto", "2 timer annullati.", "tecnico", "sera", "2 timer annullati, conto alla rovescia azzerato."),
                ("stop", "Ok, non c'è niente da fermare.", "asciutto", "mattina", "Niente da fermare, qui è tutto fermo."),
            ),
            "greeting": (
                ("ciao come stai", "Ciao. Tutto operativo.", "solenne", "mattina", "Buongiorno. Ogni sistema risponde all'appello."),
                ("ehi", "Ciao. Tutto operativo.", "pigro", "notte", "Ehi. Sveglio, più o meno."),
                ("buonasera", "Ciao. Tutto operativo.", "cordiale", "sera", "Buonasera. Qui tutto in ordine."),
            ),
            UNKNOWN: (
                ("che tempo fa domani", "Non ho capito.", "asciutto", "pomeriggio", "Non è roba per me."),
                ("raccontami una storia", "Non ho capito.", "ironico", "sera", "Storie? Non è il mio reparto."),
                ("ordina una pizza", "Non ho capito.", "cordiale", "mattina", "Mi dispiace, questo non lo so fare."),
            ),
        },
        "en": {
            "cancel": (
                ("cancel the timer", "Timer cancelled.", "playful", "afternoon", "Timer cancelled. It never happened."),
                ("stop", "Okay, nothing to stop.", "dry", "morning", "Nothing to stop, all quiet here."),
            ),
            "greeting": (
                ("hi how are you", "Hello. All systems nominal.", "solemn", "morning", "Good morning. Every system reports for duty."),
                ("hey", "Hello. All systems nominal.", "laid-back", "night", "Hey. Awake, more or less."),
            ),
            UNKNOWN: (
                ("what's the weather tomorrow", "I didn't understand.", "dry", "afternoon", "Not my department."),
                ("tell me a story", "I didn't understand.", "ironic", "evening", "Stories? Not my department."),
            ),
        },
    }

    @intent(
        "cancel",
        "the user wants to stop, cancel or dismiss (timers, radio, current action)",
        examples=(
            "annulla",
            "annulla timer",
            "annulla il timer",
            "cancella il timer",
            "ferma il timer",
            "ferma il conto alla rovescia",
            "annulla il conto alla rovescia",
            "stop",
            "basta",
            "lascia stare",
            "niente",
            "cancel",
            "cancel the timer",
            "never mind",
        ),
        fewshot=(
            ("togli il conto alla rovescia", {}),
            ("spegni quel timer", {}),
        ),
    )
    def cancel(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        assert ctx.registry is not None
        return ctx.registry.cancel(ctx)

    @intent(
        "greeting",
        "the user greets or asks how the assistant is",
        examples=(
            "ciao",
            "buongiorno",
            "buonasera",
            "come stai",
            "ciao come stai",
            "hello",
            "hi",
            "how are you",
        ),
        fewshot=(("ehi tutto bene?", {}),),
    )
    def greeting(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        return ctx.t("Ciao. Tutto operativo.", "Hello. All systems nominal.")

    def raw_match(self, text: str) -> Optional[FastMatch]:
        # Raw match so it also wins while a conversation holds the floor:
        # "switch to English" mid-"parliamo" must change PAWN, not be chat.
        return match_language(strip_fillers(normalize(text)))

    @intent(
        "language.set",
        "the user asks the assistant to speak or answer in a given language, or to pick the language automatically",
        slots={"language": SLOT_STR},
        fewshot=(
            ("da adesso rispondimi in inglese", {"language": "en"}),
            ("torna a riconoscere la lingua automaticamente", {"language": "auto"}),
        ),
        phrase=False,
    )
    def language_set(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        raw = str(slots.get("language") or "").strip().lower()
        allowed = ctx.languages()
        names = ", ".join(lang_name(c) for c in allowed)
        if raw.startswith("auto"):
            if len(allowed) < 2:
                return ctx.t(
                    "Conosco una sola lingua, non c'è niente da rilevare.",
                    "I only know one language: nothing to detect.",
                )
            ctx.set_language(AUTO)
            return ctx.t(
                "Lingua automatica: rispondo nella lingua in cui mi parli.",
                "Automatic language: I'll answer in the language you speak.",
            )
        code = resolve_alias(raw)
        if code is None or not ctx.set_language(code):
            return ctx.t(
                f"Non parlo questa lingua. Lingue attive: {names}.",
                f"I don't speak that language. Enabled languages: {names}.",
            )
        return _LOCKED.get(code) or ctx.t(
            f"Va bene, parlo {lang_name(code)}.", f"Okay, speaking {lang_name(code)}."
        )

    @intent(
        UNKNOWN,
        "anything else: weather, news, lights, jokes, chit-chat, off-topic or unclear",
        fewshot=(
            ("che tempo fa domani a Milano", {}),
            ("raccontami una barzelletta", {}),
        ),
    )
    def unknown(self, slots: dict[str, Any], ctx: CommandContext) -> str:
        return ctx.t("Non ho capito.", "I didn't understand.")
