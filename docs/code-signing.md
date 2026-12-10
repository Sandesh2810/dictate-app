# Code signing with SignPath Foundation (free for open source)

SignPath Foundation signs open-source releases for free. Their certificate makes Smart App
Control and SmartScreen trust Dictate. Their conditions, in short:

* the code is public under an OSI license (MIT here) and contains nothing proprietary;
* the project is already released (a GitHub release of the unsigned installer counts);
* builds run on GitHub-hosted runners from this repository (the workflow does this);
* a person approves every signing request, and everyone on the team uses two-factor sign-in;
* the project page shows the code signing policy and privacy policy (the README does).

Steps marked **(you)** need your own accounts, so only you can do them.

## 1. Make the repository public (you)

GitHub > `dictate-app` > Settings > General > Danger Zone > **Change visibility** > Public.
Before that, make sure two-factor authentication is on for your GitHub account.

## 2. Publish a first, unsigned release

From the `dictate-app` folder, tag the current version and push the tag. The workflow builds it
and creates the GitHub release with the installer:

```powershell
git tag v0.1.0
git push origin v0.1.0
```

## 3. Apply (you)

Fill in the form at https://signpath.org/apply with:

* Project: Dictate, https://github.com/Sandesh2810/dictate-app
* License: MIT
* Description: Windows dictation app. Hold a key, talk, and the text is typed into the active app,
  with grammar fixed. Speech goes to Deepgram and text to Anthropic using the user's own API keys.
* Download page: the repository's Releases page
* Build system: GitHub Actions on GitHub-hosted runners

Acceptance is SignPath's decision and can take a while; they email you.

## 4. Set up the SignPath project (you, after acceptance)

In https://app.signpath.io:

1. Turn on two-factor sign-in for your SignPath account.
2. **Trusted build systems**: add *GitHub.com* and link it to the Dictate project.
3. In the project, create two **artifact configurations**:

   Slug `app` (signs `dictate.exe`):

   ```xml
   <?xml version="1.0" encoding="utf-8"?>
   <artifact-configuration xmlns="http://signpath.io/artifact-configuration/v1">
     <zip-file>
       <pe-file path="dictate.exe" product-name="Dictate" product-version="0.1.0">
         <authenticode-sign />
       </pe-file>
     </zip-file>
   </artifact-configuration>
   ```

   Slug `installer` (signs the setup program):

   ```xml
   <?xml version="1.0" encoding="utf-8"?>
   <artifact-configuration xmlns="http://signpath.io/artifact-configuration/v1">
     <zip-file>
       <pe-file path="Dictate_*_x64-setup.exe" product-name="Dictate" product-version="0.1.0">
         <authenticode-sign />
       </pe-file>
     </zip-file>
   </artifact-configuration>
   ```

   When you raise the version in `src-tauri/tauri.conf.json`, raise `product-version` in both.
4. Note the **signing policy** slug (usually `release-signing`) and make yourself its approver.
5. Create an **API token** for a user that may submit to that policy (CI user or your own).

## 5. Connect GitHub to SignPath (you, in your own terminal)

From the `dictate-app` folder. The token is secret: `gh secret set` asks for it with hidden input,
so it never appears on screen or in chat.

```powershell
gh secret set SIGNPATH_API_TOKEN
gh variable set SIGNPATH_ORGANIZATION_ID
gh variable set SIGNPATH_PROJECT_SLUG
gh variable set SIGNPATH_POLICY_SLUG
```

## 6. Release a signed version

Push a new tag (for example `v0.1.1` after raising the version). The build stops twice and waits
for you to **approve** in SignPath, first for `dictate.exe`, then for the installer (it waits up
to an hour each). The release then gets the signed installer, and Smart App Control lets it run.

## What is signed

Only Dictate's own files: `dictate.exe` and the installer. The bundled Python comes from
python.org and keeps the Python Software Foundation's signatures; the build checks that every
executable file in the engine bundle is validly signed and drops unsigned optional extensions.
