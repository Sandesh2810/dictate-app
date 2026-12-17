# Dictate

Hold a key, talk, let go: what you said is typed into whatever app you are using, cleaned up
the way you meant it. Windows 10 and 11.

* **Repeated words and restarts are dropped**: "I I think we should we should move it" types
  "I think we should move it", and "can you could you send it" types "Could you send it?".
  Repeats that mean something stay ("that that approach", "had had", "very, very").
* **Fillers and self-corrections are handled**: "um", "uh"; "Tuesday, sorry, I mean Wednesday"
  keeps only Wednesday.
* **Grammar, punctuation and misheard words are fixed**: "she don't have access" becomes "She
  doesn't have access"; "their going to review it" becomes "They're going to review it";
  "I didn't went", "more better", "me and him are going", "discuss about" and "where is the
  room" questions are all put right. Sentences that are already correct, and casual speech
  ("gonna grab lunch, back in ten"), are left as they are.
* **Spoken punctuation**: say "comma", "full stop", "question mark", "new line", "new
  paragraph", "inverted comma ... inverted comma" (or "open quote ... close quote", "quote ...
  unquote") and "open bracket ... close bracket", and you get the marks. Said as words ("put a
  comma here", "in inverted commas", "the trial period", "colon cancer") they stay words.
* **Heard right**: choose your accent (Indian, British, American, Australian, New Zealand) and,
  for clinical and lab work, Deepgram's medical model. Your whole word list is checked after
  each dictation: a word that sounds like one of your terms ("next era" for Nexura, "bracket
  one" for BRCA1) is offered to Claude as a likely correction, so even a list of thousands of
  names helps, not only the first 100 the recogniser can take.
* **Your English**: British (Oxford and Cambridge spelling), Indian, American, Australian or
  Canadian. Words are respelled (color to colour), never swapped for other words.
* **Voice snippets**: say "my email address" and Dictate types the address, or a whole
  sign-off, link or template you saved.

![Dictate](branding/dictate-listening-4k.png)

## Download

Get `Dictate-<version>-windows.zip` from the [Releases](../../releases) page, unzip it
anywhere (for example your Documents folder) and double-click **Dictate.exe**. Nothing is
installed and no administrator rights are needed. The first start adds a Start menu entry and
starts Dictate with Windows (you can turn that off in Settings).

### Why it runs with Smart App Control on

Dictate has no code-signing certificate. Its only program files are python.org's own
"embeddable" Python, signed by the Python Software Foundation. `Dictate.exe` is Python's
`pythonw.exe` under another name: the same signed file. Dictate itself is Python code, which
Smart App Control does not check. The build fails if any program file in the zip is unsigned.

Dictate uses your own accounts with these services; add the keys in **Settings > API keys**:

| Service | Used for | Needed |
|---|---|---|
| [Deepgram](https://console.deepgram.com) | turning speech into text, live while you talk | yes |
| [Anthropic](https://console.anthropic.com) | fixing grammar and punctuation (Claude) | yes |
| [Groq](https://console.groq.com) | backup speech to text if Deepgram fails | optional |

Keys are stored encrypted in Windows Credential Manager and never shown again after saving.

## Using it

* **Hold `Ctrl + Alt`**, talk, release: the text is typed where your cursor is. A bar at the
  bottom right of the screen, just above the clock, appears only while you dictate, with pause,
  finish and cancel buttons. After 10 seconds it shrinks to a small dot (click it for the full
  bar again).
* **Keep the microphone ready** (Settings, off by default): dictation starts the instant you
  press the key instead of after Windows opens the microphone (0.3 s or more). Windows then
  shows its microphone icon while Dictate runs; nothing is saved or sent until you press the key.
* Dictate lives in the tray (the hidden icons by the clock): **click** it for History,
  **right-click** for Settings and Quit.
* **Tap** the key to talk hands-free; tap again to finish.
* Shortcuts that start with those keys (such as `Ctrl + Alt + T`) still work: pressing another
  key while holding them cancels that dictation.
* **History** keeps every dictation, so nothing is lost if an app or the engine stops; copy any
  entry back out from there. You can clear it (with undo).
* **Settings**: the dictation key, a shortcut, the cleanup style (grammar, light, or no AI), the
  AI model (Best: Claude Sonnet 5.5, the default; or Cheapest: Claude Haiku 5.5), your accent,
  the speech recognition model (general or medical), English spelling, your word list of names
  and jargon, voice snippets, and starting with Windows.

## Privacy

Dictate sends your voice to Deepgram (or Groq as a backup) and the transcript to Anthropic, using
your own keys, only while you dictate. It sends nothing anywhere else and the developers collect
nothing. Details: [privacy policy](docs/privacy-policy.md) and the NOTICE.txt in the zip.

## How it works

```
Dictate app (Python, app/dictate)               Speech engine (Python, engine/)
  key pressed   -> start ---------------------> opens a live Deepgram stream
  microphone    -> 16 kHz audio frames -------> streamed while you talk
  key released  -> end -----------------------> final transcript -> repeats removed in code
                                                  -> spoken punctuation turned into marks
                                                  -> sound-alike check against your word list
                                                  -> Claude cleanup and grammar pass
  types the text <- result <-------------------  (falls back to batch transcription and
                                                  rule-based cleanup if a service fails)
```

The app uses only Python's standard library and Windows itself (through `ctypes`): a
low-level keyboard hook for the dictation key, the waveIn API for the microphone, `SendInput`
to type, a tray icon, and a floating bar drawn with GDI+. The History and Settings window is a
local page (`app/dictate/ui`) shown in a Microsoft Edge app window, served only on 127.0.0.1
and protected by a random token. The engine runs as a child process, talking to the app over
a small framed protocol on stdin/stdout (`engine/dictation_engine/serve.py`). Every finished
dictation is written to History before it is typed.

## Building from source

The GitHub workflow is the reference build. With Python 3.15 on PATH:

```powershell
./scripts/build_zip.ps1                               # -> dist/Dictate-<version>-windows.zip
dist\Dictate\python.exe -m unittest discover -s app\tests -t app
```

Run from source without building: `cd app; python -m dictate` (needs `websockets`, from
`engine/requirements.txt`). Engine tests: `cd engine; python -m unittest discover -s tests -t .`

The engine is developed in a separate workspace and copied here with `scripts/sync_engine.ps1`.

## Known limits

* Windows only. The Fn key never reaches Windows, so it cannot be the dictation key.
* Apps running as administrator ignore typed text unless Dictate also runs as administrator.
* Only text clipboard contents are restored after typing.

## License

[MIT](LICENSE)
