# Dictate

Hold a key, talk, let go: what you said is typed into whatever app you are using, with the
grammar and punctuation fixed. Windows 10 and 11.

![Dictate](branding/dictate-listening-4k.png)

## Download

Get the latest installer from the [Releases](../../releases) page and run it. Dictate installs
for your Windows account only (no administrator rights needed).

Dictate uses your own accounts with these services; add the keys in **Settings > API keys**:

| Service | Used for | Needed |
|---|---|---|
| [Deepgram](https://console.deepgram.com) | turning speech into text, live while you talk | yes |
| [Anthropic](https://console.anthropic.com) | fixing grammar and punctuation (Claude) | yes |
| [Groq](https://console.groq.com) | backup speech to text if Deepgram fails | optional |

Keys are stored encrypted in Windows Credential Manager and never shown again after saving.

## Using it

* **Hold `Ctrl + Alt`**, talk, release: the text is typed where your cursor is. A bar at the
  bottom of the screen shows that Dictate is listening, with pause, finish and cancel buttons.
* **Tap** the key to talk hands-free; tap again to finish.
* Shortcuts that start with those keys (such as `Ctrl + Alt + T`) still work: pressing another
  key while holding them cancels that dictation.
* **History** keeps every dictation, so nothing is lost if an app or the engine stops; copy any
  entry back out from there. You can clear it (with undo).
* **Settings**: the dictation key, a shortcut, the cleanup style (grammar, light, or no AI), your
  word list of names and jargon, and starting with Windows.

## Privacy

Dictate sends your voice to Deepgram (or Groq as a backup) and the transcript to Anthropic, using
your own keys, only while you dictate. It sends nothing anywhere else and the developers collect
nothing. Details: [privacy policy](docs/privacy-policy.md). The installer shows this notice before
installing.

## Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by
[SignPath Foundation](https://signpath.org).

* Releases are built from this repository by GitHub Actions on GitHub-hosted runners
  ([build.yml](.github/workflows/build.yml)) and signed only after a person on the team approves
  each signing request.
* Only Dictate's own files are signed (`dictate.exe` and the installer). Bundled third-party
  files keep their own publishers' signatures or are left unsigned.

Team roles:

| Role | Members |
|---|---|
| Committers and reviewers | [Sandesh2810](https://github.com/Sandesh2810) |
| Approvers | [Sandesh2810](https://github.com/Sandesh2810) |

Changes from anyone outside the team are reviewed before they are merged.

## How it works

```
Dictate app (Rust, Tauri)                       Speech engine (Python, bundled)
  key pressed   -> start ---------------------> opens a live Deepgram stream
  microphone    -> 16 kHz audio frames -------> streamed while you talk
  key released  -> end -----------------------> final transcript -> Claude grammar pass
  types the text <- result <-------------------  (falls back to batch transcription and
                                                  rule-based cleanup if a service fails)
```

The engine runs as a child process with its own private copy of Python, talking to the app over
a small framed protocol on stdin/stdout (`engine/dictation_engine/serve.py`). Every finished
dictation is written to History before it is typed.

## Building from source

The GitHub workflow is the reference build. Locally you need Rust (MSVC toolchain), Node.js,
Python 3.15 and WebView2.

```powershell
./scripts/bundle_engine.ps1          # engine + its own Python -> engine-bundle/
cd src-tauri
cargo test
npx @tauri-apps/cli@2 build --bundles nsis
```

Engine tests: `cd engine; python -m unittest discover -s tests -t .`

The engine is developed in a separate workspace and copied here with `scripts/sync_engine.ps1`.

## Known limits

* Windows only. The Fn key never reaches Windows, so it cannot be the dictation key.
* Apps running as administrator ignore typed text unless Dictate also runs as administrator.
* Only text clipboard contents are restored after typing.

## License

[MIT](LICENSE)
