"""Writing profiles.

Profiles change *prompting only* — every profile uses the same model
(gemma4:e2b-it-qat). A profile's guidance travels with the dictation itself, so
everything before it is identical from one dictation to the next and the model
can reuse its work. Custom profiles (key -> guidance text) come from config.
"""

from __future__ import annotations

from dataclasses import dataclass

from larkyn.config import AUTO_PROFILE
from larkyn.core.interfaces import Msg
from larkyn.prompt.smart_commands import SMART_COMMANDS_GUIDANCE
from larkyn.prompt.system_prompt import BASE_SYSTEM_PROMPT, EXAMPLES, STYLE_REMINDER
from larkyn.prompt.vocabulary import vocabulary_clause


@dataclass(frozen=True)
class Profile:
    key: str
    name: str
    guidance: str  # sent with the dictation ("" for General)
    short: str = ""  # how the profile is named on screen: "Email style"

    @property
    def label(self) -> str:
        return self.short or self.name


BUILTIN_PROFILES: dict[str, Profile] = {
    "general": Profile(
        "general", "General Writing",
        "",
        "General",
    ),
    "email": Profile(
        "email", "Email",
        "Format the result as a professional email. Keep any greeting and "
        "sign-off the speaker used; if they addressed someone, keep that. Use "
        "short paragraphs. Do not invent a subject line, recipient, or closing "
        "that the speaker did not say.",
    ),
    "chat": Profile(
        "chat", "Chat Message",
        "Write it as a chat message to a colleague. Keep it short, natural and "
        "conversational, with contractions. Do not add a greeting, a sign-off or "
        "emoji that the speaker did not say.",
        "Chat",
    ),
    "technical": Profile(
        "technical", "Technical Documentation",
        "Produce concise technical documentation. Use precise, unambiguous "
        "language and consistent terminology. Prefer short declarative "
        "sentences. Preserve commands, code, file paths, and identifiers "
        "exactly as spoken.",
        "Technical",
    ),
    "meeting_notes": Profile(
        "meeting_notes", "Meeting Notes",
        "Convert the speech into structured meeting notes. Use short bullet "
        "points grouped under clear headings (e.g. Discussion, Decisions, "
        "Action Items) when the content supports them. Capture every action "
        "item and owner mentioned. Do not invent items that were not said.",
        "Meeting notes",
    ),
    "exec_summary": Profile(
        "exec_summary", "Executive Summary",
        "Write in clear, business-oriented language suitable for executives. "
        "Lead with the key point. Keep it crisp and outcome-focused while "
        "preserving every substantive point the speaker made.",
        "Executive",
    ),
    "clinical": Profile(
        "clinical", "Clinical Documentation",
        "Write as professional clinical documentation. Preserve all medical "
        "terminology, drug names, dosages, measurements, anatomy, and "
        "abbreviations exactly as spoken. Do not add, infer, or alter any "
        "clinical detail. Never invent findings.",
        "Clinical",
    ),
    "it_ops": Profile(
        "it_ops", "IT Operations",
        "Write as clear IT operations communication. Preserve hostnames, IP "
        "addresses, server names, ports, file paths, commands, and technical "
        "terminology exactly as spoken — do not normalize, reformat, or "
        "correct them. Keep numbers and identifiers verbatim.",
        "IT",
    ),
}

PROFILE_ORDER = list(BUILTIN_PROFILES.keys())

# --- "Match the app" --------------------------------------------------------
_APPS = {
    "email": {"outlook.exe", "olk.exe", "hxoutlook.exe", "thunderbird.exe", "mailbird.exe"},
    "chat": {"ms-teams.exe", "teams.exe", "slack.exe", "discord.exe", "whatsapp.exe",
             "whatsapp.root.exe", "telegram.exe", "signal.exe"},
}
AUTO_STYLES = ("general", *_APPS)  # what profile_for_app can answer
_BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"}
_SITES = [  # looked for in a browser tab's title
    ("email", ("gmail", "- outlook", "proton mail", "yahoo mail")),
    ("chat", ("microsoft teams", "slack", "whatsapp", "messenger", "google chat", "discord")),
]


def profile_for_app(exe: str, title: str = "") -> str:
    """The built-in profile that suits an app: email, chat, or general."""
    exe = (exe or "").lower()
    for key, apps in _APPS.items():
        if exe in apps:
            return key
    if exe in _BROWSERS:
        title = (title or "").lower()
        for key, names in _SITES:
            if any(name in title for name in names):
                return key
    return "general"


def all_profiles(custom_profiles: dict[str, str] | None = None) -> dict[str, Profile]:
    profiles = dict(BUILTIN_PROFILES)
    for key, guidance in (custom_profiles or {}).items():
        if key in profiles or key == AUTO_PROFILE:
            continue  # built-ins win over a clashing custom key
        profiles[key] = Profile(key, key.replace("_", " ").title(), guidance or "")
    return profiles


def get_profile(key: str, custom_profiles: dict[str, str] | None = None) -> Profile:
    return all_profiles(custom_profiles).get(key, BUILTIN_PROFILES["general"])


def _wrap(text: str) -> str:
    # A stray closing tag in the text must not end the dictation early.
    return f"<dictation>\n{text.replace('</dictation>', '').strip()}\n</dictation>"


def build_prefix(vocabulary: list[str]) -> list[Msg]:
    """Everything the model reads before the dictation. The same every time."""
    parts = [BASE_SYSTEM_PROMPT, SMART_COMMANDS_GUIDANCE]
    clause = vocabulary_clause(vocabulary)
    if clause:
        parts.append(clause)
    messages = [Msg("system", "\n\n".join(parts))]
    for said, written in EXAMPLES:
        messages += [Msg("user", _wrap(said)), Msg("assistant", written)]
    return messages


def build_messages(transcript: str, profile: Profile, vocabulary: list[str]) -> list[Msg]:
    """Assemble the chat messages for a rewrite request."""
    content = _wrap(transcript)
    if profile.guidance:
        content += f"\n\nWriting style — {profile.name}: {profile.guidance}\n\n{STYLE_REMINDER}"
    return build_prefix(vocabulary) + [Msg("user", content)]
