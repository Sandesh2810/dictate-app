# Dictate privacy policy

*Last updated: 10 December 2026*

Dictate turns your speech into typed text. This policy explains what happens to your data.

## What Dictate sends, and to whom

Dictate uses your own accounts with these services. It contacts them only while you dictate:

- **Your voice.** While you hold the dictation key, audio from your microphone is streamed to
  **Deepgram** to be transcribed. If Deepgram is unavailable, the recording may instead be sent
  to **Groq** (only if you added a Groq key).
- **The transcript.** The text is sent to **Anthropic** (Claude) to fix grammar and punctuation.

Each service handles the data under its own privacy policy and your agreement with it. Dictate
does not send your audio or text anywhere else.

## What stays on your computer

- **History.** Finished dictations are saved on your PC so you can copy them again. You can clear
  them in the History tab.
- **Failed recordings.** If every transcription service fails, the audio is kept on your PC so
  nothing you said is lost.
- **API keys.** Stored encrypted in Windows Credential Manager under your Windows account.
- **Settings and your word list.**

## What the developer collects

Nothing. Dictate has no analytics, no tracking and no account with the developer. The developer
never receives your audio, text, history or keys.

## Microphone

Dictate records only while you hold the dictation key (or while hands-free dictation is on) and
shows a bar on screen whenever it is listening.

## Removing your data

When you uninstall Dictate (Settings > Apps), tick "Delete the application data" to also remove
its settings, word list and History. To remove the stored API keys,
use **Remove** next to each key in Settings before uninstalling, or delete the entries starting
with `Dictate/` in Windows Credential Manager.

## Contact

Questions about this policy: contact the publisher through the app's Microsoft Store page.
