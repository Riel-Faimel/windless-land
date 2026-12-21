# MSIX packaging

The manifest in this directory describes a full-trust desktop MSIX that launches
the same single-file executable built by `packaging/adventure.spec`. It follows
the standard desktop package pattern (`Windows.FullTrustApplication` +
`runFullTrust`); see Microsoft's [MSIX manual conversion guide](https://learn.microsoft.com/windows/msix/desktop/desktop-to-uwp-manual-conversion).

## Build the payload

From the repository root:

```powershell
.\scripts\build-adventure-exe.ps1 -Msix
```

This produces:

```text
dist\YamAdventure.exe
dist\msix\
├─ AppxManifest.xml
├─ YamAdventure.exe
└─ Assets\
```

`-Msix` only prepares the layout; it does not sign or pack an MSIX.

## Package with MSIX Packaging Tool

1. Build the payload with `-Msix` (or copy `YamAdventure.exe`, this
   `AppxManifest.xml`, and the `Assets` directory into one folder yourself).
2. In **MSIX Packaging Tool**, create a package from that folder/application.
   You can also use the tool's Package Editor to open this folder and replace
   its generated manifest with `AppxManifest.xml`.
3. Change `Identity/@Publisher` to the exact subject of the certificate used to
   sign the package. The placeholder is `CN=Yam Adventure`.
4. If the package name must be globally unique for your release channel, change
   `Identity/@Name` (for example `YourCompany.YamAdventure`).
5. Sign the MSIX with your code-signing certificate and install it.

`Assets` are sized for the standard MSIX visual elements. Regenerate them from
the game logo with:

```powershell
python scripts\adventure-packaging-assets.py
```

The generated package needs the **runFullTrust** restricted capability because
it opens child processes for the dedicated server and client.

## Data and the DSH plugin

A packaged/frozen build does not write next to `YamAdventure.exe`. On Windows it
uses:

```text
<Documents>\YamAdventure\saves\
<Documents>\YamAdventure\saves\session.json
```

(on a default profile this is `C:\Users\<you>\Documents\YamAdventure\saves`).
Set `YAM_ADVENTURE_DATA_DIR` to move that data root. The DSH Adventure plugin
searches the source checkout's `saves/` and the `Documents\YamAdventure\saves`
fallback for its session file; for a custom location, set
`YAM_ADVENTURE_DATA_DIR` or `YAM_ADVENTURE_SESSION_FILE` for the DSH process.

The executable is a PyInstaller one-file build. The manager, server and client
are the same file; the manager invokes child processes as
`YamAdventure.exe server ...` and `YamAdventure.exe client ...`, and can open
additional local player windows. Do not rename the executable after packaging
unless you also update `Application/@Executable`.

On Windows a one-file PyInstaller executable extracts its runtime under `%TEMP%`.
If a restricted launcher reports “Could not create temporary directory”, set
`TEMP` and `TMP` to a writable folder for that launch before starting the app.
