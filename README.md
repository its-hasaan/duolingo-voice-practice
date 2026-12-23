# Duolingo Voice Practice

Practise speaking the words you already know. This script collects every word you've learned on
Duolingo and turns them into one file for [Claude](https://claude.ai). Claude then quizzes you
out loud, using your vocabulary instead of words you've never seen.

It works with any Duolingo course and needs only Python: no packages to install.

> **Unofficial.** This project isn't connected to Duolingo or Anthropic. It uses Duolingo's private web
> addresses, which can change without notice and which Duolingo's terms may not allow. Use it with
> your own account and at your own risk.

## How it works

1. **Fetch.** The script signs in as you, using your login key, and reads the learned words of your active course.
2. **Merge.** New words are added to your own list, with the date they first appeared. Words are never removed.
3. **Check.** Practice questions with words you haven't learned are left out. They come back once you learn the words.
4. **Write.** You get a file with instructions for Claude, your questions and your words.
5. **Talk.** You upload the file to Claude and start a voice call.

## Setup

You need [Python 3.9 or newer](https://www.python.org/downloads/), a Duolingo account with at least
one finished lesson, and a [Claude](https://claude.ai) account. Voice mode is
available on every Claude plan, including Free.

1. **Download the project.** Click **Code → Download ZIP** on GitHub and unzip it, or clone it.
2. **Create your settings file.** Copy `.env.example` and name the copy `.env`.
3. **Copy your Duolingo login key.**
   1. Log in at [duolingo.com](https://www.duolingo.com) in Chrome.
   2. Press **F12** and open **Application → Cookies → https://www.duolingo.com**.
   3. Copy the value of **`jwt_token`**. It is long and starts with `eyJ`.
4. **Paste it into `.env`** after `DUOLINGO_JWT=`.

> **Keep `.env` private.** Anyone with this key can use your Duolingo account. Git ignores the file,
> so it isn't committed by accident. Don't paste the key into issues or screenshots.

## Use it

1. In Duolingo, make sure the language you want is your active course.
2. Run the sync:
   - **Windows:** double-click `sync.bat`
   - **Mac or Linux:** run `python3 sync_vocab.py`
3. Start a new chat in Claude, attach `output/<Language>_for_Claude.md` and send it with a message like
   "Follow the instructions in this file. I'll switch to voice now."
4. In the same chat, tap the **sound wave** icon to start voice mode, and say "start".

Voice mode works in the Claude phone app, the desktop app and on the web. Anthropic says it works best on a phone.

- **Need more time to answer?** Hands-free mode replies when you pause. Switch to push-to-talk to think for longer.
- **Is your language supported?** Voice mode doesn't cover every Duolingo language, and languages other than
  English are in beta. See [Anthropic's voice mode guide](https://support.claude.com/en/articles/11101966-using-voice-mode)
  for the list and for how to set the voice language.

Sync again every week or two to pick up new words.

During the call you can say:

| Say | What happens |
| --- | --- |
| "help" | Claude repeats the question slowly, translates it and gives you an answer to repeat |
| "English" | Claude translates what it just said (say the language you learn *from*) |
| "next topic" or "topic 4" | Claude changes topic |
| "word drill" | Claude practises your newest words |

After the call, type `review` in the same chat to see what you struggled with.

## Use it for your language

You don't have to configure anything to switch languages: the script follows your active Duolingo
course and keeps each language's words separate.

**Swedish** comes with a ready-made practice plan. **Other languages** start as a word drill. To get
questions as well, make a plan once:

1. Run the sync. It creates `output/<Language>_plan_prompt.md`, which contains your words.
2. Paste its contents into any AI chat.
3. Save the answer as `plans/<code>.local.txt`, for example `plans/es.local.txt` for Spanish.
   The sync prints the exact file name.
4. Run the sync again.

AI can make mistakes, so have someone who knows the language look over the plan if you can.

### Plan format

```text
## 1. Greetings
¿Cómo te llamas? | What is your name? | Me llamo [my name].
```

Each line is **question | meaning | example answer**. `[my name]` becomes your `LEARNER_NAME`. Other
text in square brackets is a blank to fill in while you speak. Lines starting with a single `#` are notes.

A `.local.txt` plan is yours: Git ignores it, and it replaces the shared plan for that language. To
change the Swedish questions, copy `plans/sv.txt` to `plans/sv.local.txt` and edit the copy.

### Better word checking (optional)

Duolingo may list *dricka* (to drink) while a question uses *dricker* (drinks). For Swedish, the endings
in `languages/sv.json` connect the two. Without such a file, the script guesses by comparing how words
begin, so it sometimes gets one wrong.

To improve this, copy `languages/sv.json` to `languages/<code>.json` and change the values. You can leave any of them out:

| Key | Meaning |
| --- | --- |
| `coach_words` | Short words Claude may always say, such as "hello" and "thanks" |
| `praise` | What Claude says after a good answer |
| `endings` | Endings that can be added to a word |
| `stem_endings` | Endings that replace a word's last letters: `"a": ["er"]` turns *dricka* into *dricker* |
| `extra_known_words` | Words to treat as known, such as French *j* and *l* in *j'ai* and *l'eau* |

The check is least reliable for Japanese and Korean, where words change form and aren't neatly
separated by spaces. If good questions are left out, set `PLAN_CHECK=off`.

## Settings

All settings are in `.env`. Only the first is required.

| Setting | Default | Meaning |
| --- | --- | --- |
| `DUOLINGO_JWT` | none | Your Duolingo login key |
| `COURSE_LANGUAGE` | active course | Stop unless this course is active. A code (`es`) or an English name (`Spanish`) |
| `LEARNER_NAME` | empty | Your name, for the coach to use |
| `FOCUS_DAYS` | `14` | How many days a word counts as new |
| `PLAN_CHECK` | `on` | `off` keeps questions with words you haven't learned |
| `DRIVE_FOLDER` | empty | Also copy the Claude file and spreadsheet here, such as to a Google Drive for Desktop folder |

## Files

| Path | Contents |
| --- | --- |
| `output/<Language>_for_Claude.md` | The file to upload to Claude |
| `output/<Language>_vocab.csv` | Your words as a spreadsheet |
| `output/<Language>_plan_prompt.md` | The prompt for making a practice plan |
| `data/<code>/vocab_master.json` | Your full word list. Back this up if you care about the dates |
| `history/<code>/` | A copy of each fetch, and of your list before each merge |
| `plans/`, `languages/` | Practice questions and word-ending rules |

Your key, words and results stay on your computer, and Git ignores them. The key is sent only to
Duolingo. Your words leave your computer when you upload a file, paste the prompt, or use a synced folder.

Your first sync is the starting point, so no words count as new until the second one.

## Troubleshooting

| Message | What to do |
| --- | --- |
| "login key has expired" or "refused the login key" | Copy a fresh `jwt_token` into `.env` |
| "Your active Duolingo course is …" | Switch course in Duolingo, or empty `COURSE_LANGUAGE` |
| "Duolingo returned no learned words" | Finish at least one lesson in the course |
| "a web page instead of data" | Duolingo probably changed something. Open an issue, without your key |

## Contributing

Plans and language files for more languages are welcome: add `plans/<code>.txt` and, if you can,
`languages/<code>.json`. Please have a fluent speaker check them, and leave out personal details.

Run the tests with `python -m unittest discover -s tests`.

## License

[MIT](LICENSE)
