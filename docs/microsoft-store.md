# Publishing Dictate in the Microsoft Store

The Store is free for individual developers, and Microsoft signs the app after it passes
certification, so Smart App Control and SmartScreen trust it. You can keep the listing
hidden so only people with the link can install it.

Steps marked **(you)** need your own account and identity, so only you can do them.

## 1. Create a developer account (you, once, free)

1. Go to https://storedeveloper.microsoft.com and choose **Get started** for an individual account.
2. Sign in with your Microsoft account. Fill in your name and address, and verify your identity
   when it asks (a photo ID and a selfie). Approval can take a few days.
3. The publisher display name you choose here shows in the Store as the app's publisher.

## 2. Reserve the name "Dictate" (you)

1. In Partner Center (https://partner.microsoft.com/dashboard), open **Apps and games**, then
   **New product**, then **MSIX or PWA app**.
2. Type the name. If "Dictate" is taken, try "Dictate Voice Typing" or similar, and tell me the name
   you got so the package matches.

## 3. Copy the identity into GitHub (you, in your own terminal)

In the new product, open **Product management > Product identity**. It shows three values:

| Partner Center field | GitHub variable |
|---|---|
| Package/Identity/Name | `MSIX_IDENTITY_NAME` |
| Package/Identity/Publisher (starts with `CN=`) | `MSIX_PUBLISHER` |
| Package/Properties/PublisherDisplayName | `MSIX_PUBLISHER_DISPLAY_NAME` |

They are not secret. Set them from the `dictate-app` folder:

```powershell
gh variable set MSIX_IDENTITY_NAME
gh variable set MSIX_PUBLISHER
gh variable set MSIX_PUBLISHER_DISPLAY_NAME
```

Each command asks for the value; paste it exactly. Then start a build:

```powershell
gh workflow run build.yml
```

When it finishes, download the **Dictate-store-package** artifact. It holds
`Dictate_<version>_x64.msix`.

## 4. Fill in the submission (you)

Open the product and choose **Start submission**.

- **Pricing and availability**: Free. Under **Discoverability**, choose
  *Make this product available but not discoverable in the Store* to keep it hidden (anyone with
  the link can still install it).
- **Properties**: category *Productivity*. **Privacy policy URL** is required because the app
  uses the microphone and the internet: publish the text in `docs/privacy-policy.md` somewhere
  public (for example a public GitHub Gist) and paste the link.
- **Age ratings**: answer the questionnaire. Dictate has no user-generated content sharing,
  no purchases and no location use.
- **Packages**: upload the `.msix` file.
- **Store listings**: a short description and at least one screenshot (take one of the Dictate
  window, 1366x768 or larger).
- **Submission options > Restricted capabilities**: the package declares `runFullTrust`. Explain:
  *Dictate is a desktop app that types dictated text into whichever app has focus. It needs a
  global key hook, simulated keyboard input and a background speech engine, which require full trust.*
- **Notes for certification**: reviewers have to dictate to test the app, which needs API keys.
  Either explain that the app works with the user's own Deepgram and Anthropic keys (Settings >
  API keys), or create **separate keys with a small spending limit** just for review, put them in
  the notes, and delete those keys once the app is approved. Never reuse your everyday keys here.

Submit. Certification usually takes 1 to 3 business days. Partner Center emails you the result;
if it fails, the report says why. Send me the reasons and I will fix them.

## 5. Updates

Raise `version` in `src-tauri/tauri.conf.json` (the Store needs a higher number each time), push,
download the new `.msix` and submit it as an update in Partner Center. Installed copies update
themselves from the Store.

## What changed in the app for the Store

- The speech engine and its own private Python are bundled inside the app, so nothing on your
  Desktop is needed (`scripts/bundle_engine.ps1`).
- API keys are typed into **Settings > API keys** and kept encrypted in Windows Credential Manager.
  They are never shown again, written to files, or sent anywhere except to the services they belong to.
- The word list, History and audio kept after failed transcriptions live in the app's data folder.
- In the Store version, *Start with Windows* is off until you turn it on in Settings (Store rule).
