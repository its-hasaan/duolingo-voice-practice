import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import sync_vocab as sync  # noqa: E402


SWEDISH = sync.load_language("sv")
SPANISH = sync.load_language("es", Path("no-such-folder"))  # no rules file


def lex(text, *translations):
    return {"text": text, "translations": list(translations), "isNew": False}


def fake_jwt(payload):
    enc = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"header.{enc}.signature"


class MergeTests(unittest.TestCase):
    def test_first_sync_marks_everything_baseline(self):
        master = {"words": {}, "syncs": []}
        sync.merge(master, [lex("äta", "eat"), lex("bok", "book")], "2026-12-19")
        self.assertEqual(len(master["words"]), 2)
        self.assertTrue(all(w["baseline"] for w in master["words"].values()))
        self.assertEqual(master["syncs"][0]["new"], 0)
        self.assertEqual(sync.focus_words(master, "2026-12-19", 14), [])

    def test_second_sync_adds_new_words_and_keeps_old(self):
        master = {"words": {}, "syncs": []}
        sync.merge(master, [lex("äta", "eat"), lex("bok", "book")], "2026-12-19")
        new = sync.merge(master, [lex("äta", "eat", "to eat"), lex("kaffe", "coffee")], "2027-01-02")
        self.assertEqual(new, ["kaffe"])
        self.assertIn("bok", master["words"])  # never removed
        self.assertFalse(master["words"]["bok"]["on_duolingo"])
        self.assertEqual(master["words"]["äta"]["translations"], ["eat", "to eat"])
        self.assertEqual(master["words"]["äta"]["first_seen"], "2026-12-19")
        focus = sync.focus_words(master, "2027-01-02", 14)
        self.assertEqual([w["text"] for w in focus], ["kaffe"])

    def test_rerun_same_day_keeps_focus_words(self):
        master = {"words": {}, "syncs": []}
        sync.merge(master, [lex("äta", "eat")], "2026-12-19")
        sync.merge(master, [lex("äta", "eat"), lex("kaffe", "coffee")], "2027-01-02")
        sync.merge(master, [lex("äta", "eat"), lex("kaffe", "coffee")], "2027-01-02")
        self.assertEqual([w["text"] for w in sync.focus_words(master, "2027-01-02", 14)], ["kaffe"])

    def test_focus_window_expires(self):
        master = {"words": {}, "syncs": []}
        sync.merge(master, [lex("äta", "eat")], "2026-12-19")
        sync.merge(master, [lex("kaffe", "coffee")], "2027-01-02")
        self.assertEqual(sync.focus_words(master, "2027-01-30", 14), [])

    def test_case_insensitive_dedupe(self):
        master = {"words": {}, "syncs": []}
        sync.merge(master, [lex("Sverige", "Sweden"), lex("sverige", "Sweden")], "2026-12-19")
        self.assertEqual(len(master["words"]), 1)


class SkillParsingTests(unittest.TestCase):
    def test_skill_list(self):
        course = {"skills": [[{"id": "a", "finishedLevels": 2, "finishedLessons": 5},
                              {"id": "b", "finishedLevels": 0, "finishedLessons": 0}]]}
        self.assertEqual(sync.skills_from_skill_list(course),
                         [{"finishedLevels": 2, "finishedSessions": 5, "skillId": {"id": "a"}}])

    def test_path(self):
        course = {"pathSectioned": [{"units": [{"levels": [
            {"type": "skill", "state": "passed", "finishedSessions": 4, "pathLevelMetadata": {"skillId": {"id": "s1"}}},
            {"type": "practice", "state": "active", "finishedSessions": 1, "pathLevelClientData": {"skillIds": ["s1", "s2"]}},
            {"type": "chest", "state": "passed", "pathLevelMetadata": {"skillId": "s9"}},
            {"type": "skill", "state": "locked", "finishedSessions": 0, "pathLevelMetadata": {"skillId": "s3"}},
        ]}]}]}
        got = {s["skillId"]["id"]: s for s in sync.skills_from_path(course)}
        self.assertEqual(set(got), {"s1", "s2"})
        self.assertEqual(got["s1"]["finishedLevels"], 1)
        self.assertEqual(got["s1"]["finishedSessions"], 5)
        self.assertEqual(got["s2"]["finishedLevels"], 0)

    def test_position(self):
        course = {"pathSectioned": [
            {"units": [{"unitIndex": 0, "levels": [{"state": "passed"}]}]},
            {"units": [{"unitIndex": 1, "levels": [{"state": "passed"}]},
                       {"unitIndex": 2, "teachingObjective": "Order food", "cefrLevel": "A1",
                        "levels": [{"state": "active"}]},
                       {"unitIndex": 3, "levels": [{"state": "locked"}]}]},
        ]}
        self.assertEqual(sync.describe_position(course), "Section 2, Unit 2 of 3: Order food (CEFR A1)")

    def test_position_missing_is_blank(self):
        self.assertEqual(sync.describe_position({}), "")


class OutputTests(unittest.TestCase):
    def test_markdown_has_sections_and_words(self):
        master = {"words": {}, "syncs": []}
        sync.merge(master, [lex("äta", "eat")], "2026-12-19")
        sync.merge(master, [lex("äta", "eat"), lex("kaffe", "coffee")], "2027-01-02")
        md = sync.render_markdown(master, {"course": "Swedish from English", "position": "Section 1, Unit 3"},
                                "2027-01-02", 14, SWEDISH, "Sam")
        self.assertIn("My name is Sam.", md)
        self.assertIn("Where I am now: Section 1, Unit 3", md)
        new_section = md.split("## New words")[1].split("## All words")[0]
        self.assertIn("- kaffe = coffee", new_section)
        self.assertNotIn("äta", new_section)
        all_section = md.split("## All words I know (2)")[1]
        self.assertLess(all_section.index("Added 2027-01-02"), all_section.index("Known by 2026-12-19 (first sync)"))


class PlanTests(unittest.TestCase):
    def master_with(self, *texts):
        master = {"words": {}, "syncs": []}
        sync.merge(master, [lex(t, "x") for t in texts], "2026-12-19")
        return master

    def test_tokenize_skips_blanks_and_punctuation(self):
        self.assertEqual(sync.tokenize("Jag heter [my name]. Hur mår du?"), ["jag", "heter", "hur", "mår", "du"])

    def test_forms_cover_present_tense_and_definite(self):
        forms = sync.known_forms(self.master_with("dricka", "gilla", "jacka", "mat", "ny", "gå", "det finns"), SWEDISH)
        for word in ["dricker", "gillar", "jackan", "maten", "nya", "går", "finns", "det"]:
            self.assertIn(word, forms)
        self.assertNotIn("äter", forms)

    def test_check_plan_drops_questions_with_unknown_words(self):
        topics = [{"title": "1. Mat", "items": [
            {"question": "Dricker du kaffe?", "meaning": "", "answer": "Ja, jag dricker kaffe."},
            {"question": "Äter du fisk?", "meaning": "", "answer": "Ja."},
            {"question": "Dricker du kaffe?", "meaning": "", "answer": "Ja, gärna."},
        ]}, {"title": "2. Empty", "items": [{"question": "Äter du?", "meaning": "", "answer": ""}]}]
        forms = sync.known_forms(self.master_with("dricka", "du", "kaffe", "ja", "jag"), SWEDISH)
        kept, dropped = sync.check_plan(topics, forms, SWEDISH)
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(kept[0]["items"]), 1)
        self.assertEqual([d[1] for d in dropped], [["äter", "fisk"], ["gärna"], ["äter"]])

    def test_load_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "plan.txt"
            p.write_text("# note\n## 1. Hej\nHej! | Hi! | Hej!\n\nHur mår du? | How are you?\n", encoding="utf-8")
            plan = sync.load_plan(p)
        self.assertEqual(plan[0]["title"], "1. Hej")
        self.assertEqual(plan[0]["items"][1], {"question": "Hur mår du?", "meaning": "How are you?", "answer": ""})

    def test_markdown_includes_plan_and_name(self):
        master = self.master_with("hej")
        plan = [{"title": "1. Hej", "items": [{"question": "Vad heter du?", "meaning": "Name?", "answer": "Jag heter [my name]."}]}]
        md = sync.render_markdown(master, {}, "2026-12-19", 14, SWEDISH, "Sam", plan)
        self.assertIn("### Topic 1: Hej", md)
        self.assertIn("1. **Vad heter du?** (Name?). Example answer: *Jag heter Sam.*", md)

    def test_shipped_plan_parses(self):
        plan = sync.load_plan(sync.find_plan("sv", sync.PLANS_DIR))
        self.assertGreaterEqual(len(plan), 10)
        self.assertTrue(all(item["answer"] for t in plan for item in t["items"]))


class AnyLanguageTests(unittest.TestCase):
    def forms(self, *texts, language=SPANISH):
        return sync.known_forms(PlanTests().master_with(*texts), language)

    def test_language_names_and_matching(self):
        for wanted in ("nl", "NL-nl", "dutch"):
            self.assertTrue(sync.language_matches(wanted, "nl-NL"))
        self.assertFalse(sync.language_matches("sv", "es"))
        self.assertEqual(sync.load_language("xx")["name"], "xx")

    def test_rejects_unsafe_code(self):
        with self.assertRaises(sync.SyncError):
            sync.load_language("../x")

    def test_tokenize_other_scripts(self):
        self.assertEqual(sync.tokenize("¿Dónde está el niño?"), ["dónde", "está", "el", "niño"])
        self.assertEqual(sync.tokenize("Как дела?"), ["как", "дела"])
        self.assertEqual(sync.tokenize("हिन्दी है।"), ["हिन्दी", "है"])

    def test_guesses_forms_without_rules(self):
        forms = self.forms("hablar", "yo", "español")
        self.assertEqual(sync.unknown_words("Yo hablo español", forms, SPANISH), [])
        self.assertEqual(sync.unknown_words("Yo como pan", forms, SPANISH), ["como", "pan"])

    def test_unspaced_text(self):
        chinese = sync.load_language("zh")
        forms = self.forms("我", "喝", "茶", language=chinese)
        self.assertEqual(sync.unknown_words("我喝茶。", forms, chinese), [])
        self.assertEqual(sync.unknown_words("我喝咖啡。", forms, chinese), ["咖啡"])

    def test_local_plan_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertIsNone(sync.find_plan("nl-NL", folder))
            (folder / "nl.txt").write_text("", encoding="utf-8")
            self.assertEqual(sync.find_plan("nl-NL", folder).name, "nl.txt")
            (folder / "nl.local.txt").write_text("", encoding="utf-8")
            self.assertEqual(sync.find_plan("nl-NL", folder).name, "nl.local.txt")

    def test_bad_settings(self):
        with self.assertRaises(sync.SyncError):
            sync.focus_days_setting({"FOCUS_DAYS": "two weeks"})
        with self.assertRaises(sync.SyncError):
            sync.plan_check_setting({"PLAN_CHECK": "maybe"})


class FullRunTests(unittest.TestCase):
    """The whole sync with Duolingo and all folders replaced by fakes."""

    def run_sync(self, root, code, words, from_lang="en", **settings):
        course = {"learningLanguage": code, "fromLanguage": from_lang, "skills": [{"id": "a", "finishedLevels": 1}]}
        env = {"DUOLINGO_JWT": fake_jwt({"sub": 1}), **settings}
        with mock.patch.multiple(sync, DATA_DIR=root / "data", OUTPUT_DIR=root / "output",
                                 HISTORY_DIR=root / "history", PLANS_DIR=root / "plans",
                                 load_env=lambda: env), \
                mock.patch.multiple(sync.Duolingo, get_current_course=lambda self: course,
                                    get_learned_lexemes=lambda self, *args: words,
                                    get_profile=lambda self: {}), \
                mock.patch("builtins.print"):
            return sync.run()

    def test_two_languages_stay_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.run_sync(root, "es", [lex("hablar", "speak")])
            self.run_sync(root, "nl-NL", [lex("huis", "house")])
            spanish = (root / "output/Spanish_for_Gemini.md").read_text(encoding="utf-8")
            dutch = json.loads((root / "data/nl-NL/vocab_master.json").read_text(encoding="utf-8"))
            self.assertIn("WORD COACH", spanish)
            self.assertIn("hablar = speak", spanish)
            self.assertNotIn("Swedish", spanish)
            self.assertEqual(list(dutch["words"]), ["huis"])
            self.assertTrue((root / "output/Dutch_vocab.csv").exists())

    def test_plan_and_help_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plans").mkdir()
            (root / "plans/en.local.txt").write_text("## 1. Food\nDo you drink tea? | x | Yes.\n", encoding="utf-8")
            words = [lex(w, "x") for w in ("do", "you", "drink", "yes")]
            self.run_sync(root, "en", words, "es")
            out = root / "output/English_for_Gemini.md"
            self.assertIn("WORD COACH", out.read_text(encoding="utf-8"))  # "tea" is unknown
            self.run_sync(root, "en", words, "es", PLAN_CHECK="off")
            text = out.read_text(encoding="utf-8")
            self.assertIn("Do you drink tea?", text)
            self.assertIn("simple Spanish", text)
            self.assertNotIn("is one I have learned", text)

    def test_wrong_course_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(sync.SyncError):
                self.run_sync(Path(tmp), "es", [lex("hablar")], COURSE_LANGUAGE="sv")


class JwtTests(unittest.TestCase):
    def test_user_id_from_jwt(self):
        self.assertEqual(sync.Duolingo(fake_jwt({"sub": 12345})).user_id, 12345)

    def test_expired_jwt(self):
        with self.assertRaises(sync.SyncError):
            sync.Duolingo(fake_jwt({"sub": 1, "exp": 1}))

    def test_garbage_jwt(self):
        with self.assertRaises(sync.SyncError):
            sync.Duolingo("not-a-token")


if __name__ == "__main__":
    unittest.main()
