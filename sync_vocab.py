"""Sync your Duolingo vocabulary into a file you can give to Gemini for voice practice.

Works for any Duolingo course. Run it (or double-click sync.bat) every couple of weeks. Each run:
  1. Fetches every word Duolingo says you've learned in your active course.
  2. Merges them into data/<language>/vocab_master.json (words are never removed;
     each keeps the date it first appeared).
  3. Writes <Language>_for_Gemini.md, <Language>_vocab.csv and <Language>_plan_prompt.md to output/.
  4. Saves the raw fetch to history/<language>/ for safety.

Uses only the Python standard library. Settings live in .env, language rules in
languages/<code>.json and practice questions in plans/<code>.txt.
"""

from __future__ import annotations

import base64
import csv
import json
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_FILE = ROOT / ".env"
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "output"
HISTORY_DIR = ROOT / "history"
LANGUAGES_DIR = ROOT / "languages"
PLANS_DIR = ROOT / "plans"
MASTER_FILE_NAME = "vocab_master.json"
NAME_BLANK = "[my name]"

BASE_URL = "https://www.duolingo.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DONE_STATES = {"completed", "legendary", "passed"}
SKIP_LEVEL_TYPES = {"chest", "unit_review"}

LANGUAGE_NAMES = {
    "ar": "Arabic", "bn": "Bengali", "ca": "Catalan", "cs": "Czech", "cy": "Welsh", "da": "Danish",
    "de": "German", "el": "Greek", "en": "English", "eo": "Esperanto", "es": "Spanish", "fi": "Finnish",
    "fr": "French", "ga": "Irish", "gd": "Scottish Gaelic", "gn": "Guarani", "he": "Hebrew", "hi": "Hindi",
    "ht": "Haitian Creole", "hu": "Hungarian", "hv": "High Valyrian", "id": "Indonesian", "it": "Italian",
    "ja": "Japanese", "ko": "Korean", "la": "Latin", "nb": "Norwegian", "nl": "Dutch", "no": "Norwegian",
    "nv": "Navajo", "pl": "Polish", "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "sv": "Swedish",
    "sw": "Swahili", "ta": "Tamil", "te": "Telugu", "th": "Thai", "tl": "Tagalog", "tlh": "Klingon",
    "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese", "xh": "Xhosa", "yi": "Yiddish",
    "zh": "Chinese", "zs": "Chinese", "zu": "Zulu",
}


class SyncError(Exception):
    """A problem with a plain-language explanation for the user."""


# ---------------------------------------------------------------- settings

def load_env(path: Path | None = None) -> dict[str, str]:
    path = path or ENV_FILE
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def decode_jwt(token: str) -> dict:
    """Read the (unverified) payload of the Duolingo login key."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception as exc:  # noqa: BLE001
        raise SyncError(
            "The DUOLINGO_JWT in .env doesn't look like a Duolingo login key.\n"
            "Copy the full value of the 'jwt_token' cookie again (see README.md)."
        ) from exc


def focus_days_setting(env: dict[str, str]) -> int:
    value = env.get("FOCUS_DAYS") or "14"
    if not value.isdigit() or int(value) < 1:
        raise SyncError(f"FOCUS_DAYS in .env must be a whole number of days, like 14 (it is {value!r}).")
    return int(value)


def plan_check_setting(env: dict[str, str]) -> bool:
    value = (env.get("PLAN_CHECK") or "on").lower()
    if value not in ("on", "off"):
        raise SyncError(f"PLAN_CHECK in .env must be 'on' or 'off' (it is {value!r}).")
    return value == "on"


# ---------------------------------------------------------------- languages

def code_variants(code: str) -> list[str]:
    """Duolingo uses codes like 'nl-NL'; files may be named 'nl-NL' or just 'nl'."""
    return list(dict.fromkeys([code, code.split("-")[0]]))


def language_name(code: str) -> str:
    return next((LANGUAGE_NAMES[c] for c in code_variants(code) if c in LANGUAGE_NAMES), code)


def language_matches(wanted: str, code: str) -> bool:
    options = code_variants(code) + [language_name(code)]
    return wanted.strip().lower() in {o.lower() for o in options}


def load_language(code: str, folder: Path | None = None) -> dict:
    """Settings for a language. Every key in languages/<code>.json is optional, and so is the file."""
    if not re.fullmatch(r"[A-Za-z0-9-]+", code):
        raise SyncError(f"Duolingo returned an unexpected language code: {code!r}")
    language = {"name": language_name(code), "coach_words": [], "praise": "", "endings": [],
                "stem_endings": {}, "extra_known_words": []}
    for variant in code_variants(code):
        path = (folder or LANGUAGES_DIR) / f"{variant}.json"
        if path.exists():
            try:
                language.update(json.loads(path.read_text(encoding="utf-8-sig")))
            except ValueError as exc:
                raise SyncError(f"{path} isn't valid JSON: {exc}") from exc
            break
    language["code"] = code
    return language


# ---------------------------------------------------------------- Duolingo API

class Duolingo:
    def __init__(self, jwt: str):
        self.jwt = jwt
        claims = decode_jwt(jwt)
        self.user_id = claims.get("sub")
        if not self.user_id:
            raise SyncError("Couldn't find your user id inside the login key. Copy 'jwt_token' again.")
        exp = claims.get("exp")
        if exp and exp < time.time():
            raise SyncError(
                "Your Duolingo login key has expired.\n"
                "Log in at duolingo.com, copy a fresh 'jwt_token' cookie into .env, and run again."
            )

    def _request(self, url: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
        req.add_header("Authorization", f"Bearer {self.jwt}")
        req.add_header("Cookie", f"jwt_token={self.jwt}")
        req.add_header("User-Agent", USER_AGENT)
        req.add_header("Accept", "application/json")
        if body is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise SyncError(
                    f"Duolingo refused the login key (HTTP {exc.code}). It has probably expired.\n"
                    "Log in at duolingo.com, copy a fresh 'jwt_token' cookie into .env, and run again."
                ) from exc
            raise
        except urllib.error.URLError as exc:
            raise SyncError(f"Couldn't reach duolingo.com ({exc.reason}). Check your internet connection.") from exc
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SyncError(
                "Duolingo answered with a web page instead of data. The hidden address may have changed;\n"
                f"first 200 characters of the answer: {raw[:200]!r}"
            ) from exc

    def get_profile(self) -> dict:
        url = f"{BASE_URL}/2017-06-30/users/{self.user_id}?fields=username,streak,totalXp&_={int(time.time() * 1000)}"
        try:
            return self._request(url)
        except Exception:  # noqa: BLE001 - nice-to-have only
            return {}

    def get_current_course(self) -> dict:
        url = f"{BASE_URL}/2017-06-30/users/{self.user_id}?fields=currentCourse&_={int(time.time() * 1000)}"
        course = self._request(url).get("currentCourse") or {}
        if not course.get("learningLanguage"):
            raise SyncError("Duolingo didn't return an active course for your account.")
        return course

    def get_learned_lexemes(self, learning: str, from_lang: str, progressed_skills: list[dict]) -> list[dict]:
        words: list[dict] = []
        start: int | None = 0
        limit = 100
        while isinstance(start, int):
            url = (f"{BASE_URL}/2017-06-30/users/{self.user_id}/courses/{learning}/{from_lang}"
                   f"/learned-lexemes?limit={limit}&sortBy=LEARNED_DATE&startIndex={start}")
            try:
                resp = self._request(url, {"lastTotalLexemeCount": 0, "progressedSkills": progressed_skills})
            except urllib.error.HTTPError as exc:
                if exc.code == 413 and limit > 50:
                    limit = 50
                    continue
                raise SyncError(f"Duolingo returned HTTP {exc.code} while listing words.") from exc
            page = resp.get("learnedLexemes") or []
            words.extend(page)
            nxt = (resp.get("pagination") or {}).get("nextStartIndex")
            if not page or not isinstance(nxt, int) or nxt <= start:
                break
            start = nxt
        return words


# ---------------------------------------------------------------- course parsing

def _flatten(items) -> list:
    out = []
    for item in items or []:
        if isinstance(item, list):
            out.extend(_flatten(item))
        else:
            out.append(item)
    return out


def _skill_id(value) -> str | None:
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) and value else None


def skills_from_skill_list(course: dict) -> list[dict]:
    """progressedSkills built from currentCourse.skills (one way the web app does it)."""
    result = []
    for skill in _flatten(course.get("skills")):
        if not isinstance(skill, dict):
            continue
        sid = _skill_id(skill.get("id"))
        levels = skill.get("finishedLevels") or 0
        lessons = skill.get("finishedLessons") or 0
        if sid and (levels > 0 or lessons > 0):
            result.append({"finishedLevels": levels, "finishedSessions": lessons, "skillId": {"id": sid}})
    return result


def skills_from_path(course: dict) -> list[dict]:
    """progressedSkills built by walking currentCourse.pathSectioned (the learning path)."""
    acc: dict[str, dict] = {}
    for section in course.get("pathSectioned") or []:
        for unit in section.get("units") or []:
            for level in unit.get("levels") or []:
                if level.get("type") in SKIP_LEVEL_TYPES:
                    continue
                ids: list[str] = []
                for key in ("pathLevelMetadata", "pathLevelClientData"):
                    meta = level.get(key) or {}
                    sid = _skill_id(meta.get("skillId"))
                    if sid:
                        ids.append(sid)
                    ids.extend(s for s in (_skill_id(x) for x in meta.get("skillIds") or []) if s)
                done = level.get("state") in DONE_STATES
                sessions = level.get("finishedSessions") or 0
                for sid in dict.fromkeys(ids):
                    entry = acc.setdefault(sid, {"finishedLevels": 0, "finishedSessions": 0})
                    if done:
                        entry["finishedLevels"] += 1
                    entry["finishedSessions"] += sessions
    return [
        {"finishedLevels": v["finishedLevels"], "finishedSessions": v["finishedSessions"], "skillId": {"id": k}}
        for k, v in acc.items()
        if v["finishedLevels"] > 0 or v["finishedSessions"] > 0
    ]


def describe_position(course: dict) -> str:
    """Best-effort 'Section X, Unit Y: topic' for where the learner is now."""
    try:
        for s_index, section in enumerate(course.get("pathSectioned") or [], start=1):
            units = section.get("units") or []
            for u_index, unit in enumerate(units, start=1):
                if any(level.get("state") == "active" for level in unit.get("levels") or []):
                    # Duolingo's unitIndex counts across the whole course; the app numbers units per section.
                    label = f"Section {s_index}, Unit {u_index} of {len(units)}"
                    topic = unit.get("teachingObjective")
                    if topic:
                        label += f": {topic}"
                    if unit.get("cefrLevel"):
                        label += f" (CEFR {unit['cefrLevel']})"
                    return label
    except Exception:  # noqa: BLE001 - purely informational
        pass
    return ""


# ---------------------------------------------------------------- merging

def load_master(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"words": {}, "syncs": []}


def merge(master: dict, lexemes: list[dict], today: str) -> list[str]:
    """Merge fetched words into master in place. Returns the keys of brand-new words."""
    words: dict = master.setdefault("words", {})
    is_first_sync = not master.get("syncs")
    fetched_keys = set()
    new_keys: list[str] = []
    for lex in lexemes:
        text = (lex.get("text") or "").strip()
        if not text:
            continue
        key = text.lower()
        fetched_keys.add(key)
        translations = [t.strip() for t in lex.get("translations") or [] if isinstance(t, str) and t.strip()]
        entry = words.get(key)
        if entry is None:
            entry = {"text": text, "translations": [], "first_seen": today, "baseline": is_first_sync}
            words[key] = entry
            new_keys.append(key)
        for t in translations:
            if t not in entry["translations"]:
                entry["translations"].append(t)
        entry["last_seen"] = today
    for key, entry in words.items():
        entry["on_duolingo"] = key in fetched_keys
    master["syncs"].append({"date": today, "fetched": len(fetched_keys), "new": 0 if is_first_sync else len(new_keys)})
    return new_keys


def focus_words(master: dict, today: str, days: int) -> list[dict]:
    """Words first seen within the last `days` days (not counting the first-ever sync)."""
    cutoff = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    picked = [w for w in master["words"].values() if not w.get("baseline") and w["first_seen"] > cutoff]
    return sorted(picked, key=lambda w: (w["first_seen"], w["text"].lower()), reverse=True)


# ---------------------------------------------------------------- practice plan

def tokenize(text: str) -> list[str]:
    """Lower-case words in any alphabet, ignoring [blanks] like [my name]."""
    text = unicodedata.normalize("NFC", re.sub(r"\[[^\]]*\]", " ", text).lower())
    # Letters plus combining marks: Hindi vowel signs, for example, aren't matched by \w.
    return "".join(ch if unicodedata.category(ch)[0] in "LM" else " " for ch in text).split()


def word_forms(word: str, language: dict) -> set[str]:
    """Simple beginner forms of a listed word, from the endings in languages/<code>.json.

    Generous on purpose: it only has to stop words whose stem you've never seen.
    """
    forms = {word}
    forms.update(word + ending for ending in language["endings"])
    if len(word) > 2:
        for last, endings in language["stem_endings"].items():  # Swedish "a": dricka -> dricker
            if last and word.endswith(last):
                forms.update(word[:-len(last)] + ending for ending in endings)
    return forms


def known_forms(master: dict, language: dict) -> set[str]:
    forms: set[str] = set()
    for text in [w["text"] for w in master["words"].values()] + language["extra_known_words"]:
        for token in tokenize(text):
            forms |= word_forms(token, language)
    return forms


def _same_stem(a: str, b: str) -> bool:
    """Guess for languages without ending rules: hablar/hablo match, hablar/comer don't."""
    shared = 0
    for x, y in zip(a, b):
        if x != y:
            break
        shared += 1
    return shared >= 3 and max(len(a), len(b)) - shared <= 3


def _is_unspaced(token: str) -> bool:
    """Chinese, Japanese, Korean and Thai text can't be split into dictionary words by spaces."""
    return any("\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af"
               or "\u0e00" <= ch <= "\u0e7f" for ch in token)


def _uncovered(token: str, forms: set[str]) -> list[str]:
    """Parts of an unspaced token left over after taking out known words, longest first."""
    unknown, rest, i = [], "", 0
    while i < len(token):
        end = next((j for j in range(len(token), i, -1) if token[i:j] in forms), None)
        if end is None:
            rest += token[i]
            i += 1
            continue
        if rest:
            unknown.append(rest)
            rest = ""
        i = end
    return unknown + ([rest] if rest else [])


def unknown_words(text: str, forms: set[str], language: dict) -> list[str]:
    has_rules = bool(language["endings"] or language["stem_endings"])
    unknown: list[str] = []
    for token in tokenize(text):
        if token in forms:
            continue
        if _is_unspaced(token):
            unknown.extend(_uncovered(token, forms))
        elif has_rules or not any(_same_stem(token, form) for form in forms):
            unknown.append(token)
    return list(dict.fromkeys(unknown))


def find_plan(code: str, folder: Path | None = None) -> Path | None:
    """Your own plans/<code>.local.txt wins over the shared plans/<code>.txt."""
    for suffix in (".local.txt", ".txt"):
        for variant in code_variants(code):
            path = (folder or PLANS_DIR) / f"{variant}{suffix}"
            if path.exists():
                return path
    return None


def load_plan(path: Path | None) -> list[dict]:
    """Read a plan file into [{title, items: [{question, meaning, answer}]}]."""
    if path is None:
        return []
    topics: list[dict] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if line.startswith("## "):
            topics.append({"title": line[3:].strip(), "items": []})
        elif line and not line.startswith("#") and "|" in line and topics:
            parts = [p.strip() for p in line.split("|")]
            topics[-1]["items"].append({"question": parts[0], "meaning": parts[1] if len(parts) > 1 else "",
                                        "answer": parts[2] if len(parts) > 2 else ""})
    return [t for t in topics if t["items"]]


def check_plan(topics: list[dict], forms: set[str], language: dict) -> tuple[list[dict], list[tuple[str, list[str]]]]:
    """Keep only questions whose question and example answer use known words."""
    kept, dropped = [], []
    for topic in topics:
        good = []
        for item in topic["items"]:
            unknown = unknown_words(item["question"] + " " + item["answer"], forms, language)
            if unknown:
                dropped.append((item["question"], unknown))
            else:
                good.append(item)
        if good:
            kept.append({"title": topic["title"], "items": good})
    return kept, dropped


# ---------------------------------------------------------------- output

def _line(word: dict) -> str:
    trans = "; ".join(word["translations"][:4])
    return f"- {word['text']} = {trans}" if trans else f"- {word['text']}"


def _allowed_words(language: dict) -> str:
    if language["coach_words"]:
        return f"these words: {', '.join(language['coach_words'])}."
    return f"the everyday {language['name']} words for hello, good!, yes, no, thanks, okay and goodbye."


def quiz_instructions(language: dict, helper: str) -> list[str]:
    """How Gemini should run the call when there is a practice plan."""
    name = language["name"]
    praise = f"say \"{language['praise']}\"" if language["praise"] else f"praise me with one {name} word"
    return [
        f"You are my {name} QUIZ COACH, not a chat partner. You lead; you follow the Practice plan below.",
        "",
        "### The most important rule",
        "",
        f"The ONLY {name} you may say is:",
        "- the questions and example answers from the Practice plan, exactly word for word, and",
        f"- {_allowed_words(language)}",
        "",
        f"Everything else you say (instructions, help, corrections) must be in short, simple {helper}. "
        f"Never make up your own {name} sentences, not even short ones. Never change the words of a question. "
        f"Never continue the conversation from what I say: do not react to my answer with new {name} and do not "
        "ask follow-up questions that are not in the plan.",
        "",
        "### How each question works",
        "",
        f"1. Say the {name} question SLOWLY, with a short pause between words.",
        "2. Wait for my answer. Give me time to think.",
        f"3. If my answer makes sense (it doesn't have to be perfect): {praise}. If I made a mistake, "
        f"say the correct {name} from the example answer, slowly, and ask me to repeat it once. "
        "Then go to the next question.",
        "4. If I'm silent, say \"help\", or say I don't understand: say the question again more slowly, "
        f"tell me what it means in {helper}, then say the example answer slowly and ask me to repeat it after you. "
        "Then go to the next question.",
        f"5. If I say \"{helper}\", tell me the {helper} meaning of the last {name} you said.",
        "",
        "### How the call goes",
        "",
        "- Start with Topic 1. Ask about 5 questions from a topic, in a random order, then move to the next topic. "
        "The topics go from easy to harder.",
        "- If I say \"next topic\" or a topic number (like \"topic 4\"), go there.",
        f"- If I say something off-plan, answer in one short {helper} sentence, then ask the next question from the plan.",
        f"- When I say \"word drill\": say each word from the New words section slowly in {name}, then its {helper} "
        "meaning, and ask me to repeat it. If that section is empty, use 10 easy words from the Practice plan. "
        "Don't put the words into new sentences.",
        "",
        f"When I say \"review\" after the call: (1) list any {name} you said that is NOT in the Practice plan, "
        "and (2) list the questions and words I struggled with.",
        "",
    ]


def drill_instructions(language: dict, helper: str) -> list[str]:
    """How Gemini should run the call when there is no practice plan yet: single words only."""
    name = language["name"]
    return [
        f"You are my {name} WORD COACH, not a chat partner. You lead a drill of the words listed below.",
        "",
        "### The most important rule",
        "",
        f"The ONLY {name} you may say is:",
        "- the words listed in this file, exactly as written, and",
        f"- {_allowed_words(language)}",
        "",
        f"Everything else you say must be in short, simple {helper}. Never make up {name} sentences.",
        "",
        "### How the call goes",
        "",
        "- Start with the New words section. When it is finished or empty, pick random words from All words I know.",
        f"- First round, 10 words: say the {name} word slowly and ask me what it means.",
        f"- Second round, the same 10 words: say the {helper} meaning and ask me for the {name} word.",
        "- If I'm wrong, silent, or say \"help\": say the word and its meaning, and ask me to repeat the word once.",
        "- Then start again with 10 other words.",
        "",
        "When I say \"review\" after the call: list the words I struggled with.",
        "",
    ]


def render_markdown(master: dict, info: dict, today: str, focus_days: int, language: dict, learner_name: str = "",
                    plan: list[dict] | None = None, checked: bool = True) -> str:
    words = list(master["words"].values())
    focus = focus_words(master, today, focus_days)
    first_sync = master["syncs"][0]["date"] if master["syncs"] else today
    plan = plan or []
    name = language["name"]
    helper = info.get("from_language") or "English"

    lines = [f"# My {name} practice plan from Duolingo ({today})", ""]
    facts = [f"Course: {info.get('course', name)}"]
    if info.get("position"):
        facts.append(f"Where I am now: {info['position']}")
    facts.append(f"Words I know: {len(words)}")
    facts.append(f"New in the last {focus_days} days: {len(focus)}")
    lines += [f"- {f}" for f in facts] + [""]

    name_line = f"My name is {learner_name}. " if learner_name else ""
    instructions = (quiz_instructions if plan else drill_instructions)(language, helper)
    lines += [
        "## Instructions for you (Gemini)",
        "",
        f"{name_line}I am a beginner in {name} and I can't hold a conversation yet. This is a voice call. "
        + instructions[0],
    ] + instructions[1:]

    if plan:
        lines += ["## Practice plan", ""]
        intro = "Ask the questions exactly as written."
        if checked:
            intro = f"Every {name} word here is one I have learned. " + intro
        lines += [intro, ""]
        for t_index, topic in enumerate(plan, start=1):
            title = re.sub(r"^\d+\.\s*", "", topic["title"])
            lines += [f"### Topic {t_index}: {title}", ""]
            for q_index, item in enumerate(topic["items"], start=1):
                question, answer = item["question"], item["answer"]
                if learner_name:
                    question = question.replace(NAME_BLANK, learner_name)
                    answer = answer.replace(NAME_BLANK, learner_name)
                line = f"{q_index}. **{question}** ({item['meaning']})"
                if answer:
                    line += f". Example answer: *{answer}*"
                lines.append(line)
            lines.append("")

    lines.append(f"## New words: last {focus_days} days (for the word drill)")
    lines.append("")
    if focus:
        lines += [_line(w) for w in focus]
    else:
        lines.append("(None yet. New words appear here from the next sync on.)")
    lines.append("")

    lines.append(f"## All words I know ({len(words)})")
    lines.append("")
    lines.append("For reference and for the review only. Do NOT build new sentences from this list.")
    lines.append("")
    by_date: dict[str, list[dict]] = {}
    for w in words:
        group = f"Known by {first_sync} (first sync)" if w.get("baseline") else f"Added {w['first_seen']}"
        by_date.setdefault(group, []).append(w)
    ordered = sorted(by_date.items(), key=lambda kv: ("0" if "first sync" in kv[0] else "1") + kv[0], reverse=True)
    for group, group_words in ordered:
        lines += [f"### {group}", ""]
        lines += [_line(w) for w in sorted(group_words, key=lambda w: w["text"].lower())]
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_plan_prompt(master: dict, info: dict, language: dict) -> str:
    """A prompt to paste into any AI chat to get a practice plan in the right format."""
    name = language["name"]
    helper = info.get("from_language") or "English"
    words = sorted(master["words"].values(), key=lambda w: w["text"].lower())
    return "\n".join([
        f"Write a {name} speaking practice plan for me. I am a beginner and I know only the words listed below.",
        "",
        "Rules:",
        "- Write 10 topics, from easy to harder, with about 8 short questions each.",
        "- Use only words from my list, in simple forms of them. Don't use any other words.",
        f"- Every question must be correct, natural {name} that I could be asked in daily life.",
        f"- Give each question its {helper} meaning and one short example answer in {name}.",
        f"- Write {NAME_BLANK} where my own name goes, and other blanks like [city] in square brackets.",
        "- Reply with the plan only, as plain text, in exactly this format:",
        "",
        f"## 1. Topic name ({helper} name)",
        f"{name} question | {helper} meaning | Example answer in {name}",
        "",
        f"My words ({len(words)}):",
        "",
    ] + [_line(w) for w in words]) + "\n"


def write_csv(master: dict, path: Path, today: str, focus_days: int, language: dict, helper: str) -> None:
    focus_keys = {w["text"].lower() for w in focus_words(master, today, focus_days)}
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([language["name"].lower(), helper.lower(), "first_seen", "new"])
        for w in sorted(master["words"].values(), key=lambda w: w["text"].lower()):
            writer.writerow([w["text"], "; ".join(w["translations"]),
                             "first sync" if w.get("baseline") else w["first_seen"],
                             "yes" if w["text"].lower() in focus_keys else ""])


def write_json_atomic(path: Path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- main

def fetch(env: dict) -> tuple[list[dict], dict, dict]:
    jwt = env.get("DUOLINGO_JWT", "")
    if not jwt or jwt.startswith("paste"):
        raise SyncError("Copy .env.example to .env and paste your Duolingo 'jwt_token' cookie into it (see README.md).")
    client = Duolingo(jwt)
    course = client.get_current_course()
    learning = course["learningLanguage"]
    from_lang = course.get("fromLanguage") or "en"
    wanted = env.get("COURSE_LANGUAGE", "")
    if wanted and not language_matches(wanted, learning):
        raise SyncError(
            f"Your active Duolingo course is {language_name(learning)} ({learning}), but COURSE_LANGUAGE in .env "
            f"is {wanted}.\nSwitch course in the Duolingo app, or change or empty COURSE_LANGUAGE, then run again."
        )
    language = load_language(learning)

    lexemes: list[dict] = []
    for build in (skills_from_skill_list, skills_from_path):
        progressed = build(course)
        if progressed:
            lexemes = client.get_learned_lexemes(learning, from_lang, progressed)
            if lexemes:
                break
    if not lexemes:
        raise SyncError("Duolingo returned no learned words. Have you finished at least one lesson in this course?")

    profile = client.get_profile()
    info = {
        "course": f"{language['name']} from {language_name(from_lang)}",
        "from_language": language_name(from_lang),
        "position": describe_position(course),
        "username": profile.get("username"),
        "streak": profile.get("streak"),
        "totalXp": profile.get("totalXp"),
    }
    return lexemes, info, language


def run() -> int:
    env = load_env()
    today = date.today().isoformat()
    focus_days = focus_days_setting(env)
    checking = plan_check_setting(env)

    print("Fetching your words from Duolingo...")
    lexemes, info, language = fetch(env)
    print(f"  Duolingo lists {len(lexemes)} learned words ({info['course']}).")

    data_dir, history_dir = DATA_DIR / language["code"], HISTORY_DIR / language["code"]
    for d in (data_dir, OUTPUT_DIR, history_dir):
        d.mkdir(parents=True, exist_ok=True)
    master_file = data_dir / MASTER_FILE_NAME
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    write_json_atomic(history_dir / f"duolingo_fetch_{stamp}.json", {"info": info, "lexemes": lexemes})

    master = load_master(master_file)
    if master_file.exists():
        shutil.copy2(master_file, history_dir / f"vocab_master_before_{stamp}.json")
    new_keys = merge(master, lexemes, today)
    master["last_info"] = info
    write_json_atomic(master_file, master)

    plan_file = find_plan(language["code"])
    plan, dropped = load_plan(plan_file), []
    if checking:
        plan, dropped = check_plan(plan, known_forms(master, language), language)
    file_name = re.sub(r"[^\w-]+", "_", language["name"])
    gemini_file = OUTPUT_DIR / f"{file_name}_for_Gemini.md"
    csv_file = OUTPUT_DIR / f"{file_name}_vocab.csv"
    prompt_file = OUTPUT_DIR / f"{file_name}_plan_prompt.md"
    gemini_file.write_text(render_markdown(master, info, today, focus_days, language, env.get("LEARNER_NAME", ""),
                                           plan, checking), encoding="utf-8")
    write_csv(master, csv_file, today, focus_days, language, info["from_language"])
    prompt_file.write_text(render_plan_prompt(master, info, language), encoding="utf-8")

    total = len(master["words"])
    if len(master["syncs"]) == 1:
        print(f"  First sync: saved {total} words as your starting vocabulary.")
    else:
        print(f"  {len(new_keys)} new words since the last sync. {total} words in total.")
    if info.get("position"):
        print(f"  Where you are: {info['position']}")
    asked = sum(len(t["items"]) for t in plan)
    if plan:
        print(f"  Practice plan: {asked} questions in {len(plan)} topics"
              + (", all using only your words." if checking else " (word check is off)."))
    elif plan_file:
        print(f"  Practice plan: no usable questions in {plan_file}, so this is a word drill.")
    else:
        print(f"  No practice plan for {language['name']} yet, so this is a word drill. To get questions too, paste\n"
              f"  {prompt_file}\n  into an AI chat and save the answer as "
              f"{PLANS_DIR / (language['code'] + '.local.txt')}")
    if dropped:
        print(f"  Left out {len(dropped)} question(s) with words you haven't learned yet:")
        for question, unknown in dropped:
            print(f"    - {question}  (unknown: {', '.join(unknown)})")

    drive = env.get("DRIVE_FOLDER", "")
    if drive:
        drive_path = Path(drive)
        try:
            drive_path.mkdir(parents=True, exist_ok=True)
            shutil.copy2(gemini_file, drive_path / gemini_file.name)
            shutil.copy2(csv_file, drive_path / csv_file.name)
            print(f"  Copied to: {drive_path}")
        except OSError as exc:
            print(f"  Skipped the DRIVE_FOLDER copy ({exc}). The local files are fine.")

    print(f"\nDone. Upload this file to Gemini:\n  {gemini_file}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        return run()
    except SyncError as exc:
        print(f"\nSync stopped: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
