# Install and start Jobcu

You need a Mac or Windows computer and an internet connection. You do not need programming
experience or a Jobcu account. If you already have a Jobcu folder, skip Download and go to
[Start Jobcu](#start-jobcu).

## Download

1. Open [Jobcu on GitHub](https://github.com/UtkuDenizAltiok/jobcu). GitHub is where Jobcu's
   application files are published. You do not need a GitHub account or invitation to download.
2. Click the **Code** button above the list of files, then click **Download ZIP**.
3. Find the downloaded file, usually named `jobcu-main.zip`, in your Downloads folder.
4. Unpack it: on Mac, double-click the ZIP file; on Windows, right-click it, choose
   **Extract All**, and follow the prompts. This creates a normal folder named `jobcu-main`.
5. Move that folder somewhere you can find it again, such as Documents. Open the folder.

If you need more help unpacking, follow [Apple's ZIP instructions](https://support.apple.com/guide/mac-help/zip-and-unzip-files-and-folders-on-mac-mchlp2528/mac)
or [Microsoft's ZIP instructions](https://support.microsoft.com/en-us/windows/experience/storage-filemanagement/zip-and-unzip-files).

The folder contains the app and its guides. Your personal Jobcu data is stored separately.
Jobcu is free and open source under the [MIT License](../../LICENSE).

## Start Jobcu

Find the start file inside the unpacked Jobcu folder. Open it from the folder, not from
inside the ZIP download.

### On Mac

1. Double-click **Start Jobcu.command**.
2. If macOS blocks it and you trust this Jobcu download, open **System Settings → Privacy &
   Security** and look for **Open Anyway** for the file you just tried to open. Confirm opening
   it if asked. If this option is unavailable, see [Troubleshooting](troubleshooting.md#jobcu-will-not-open).
3. A Terminal window opens. This is the text window that runs Jobcu. You do not need to type
   commands into it.

Apple explains the security prompt in [Safely open apps on your Mac](https://support.apple.com/en-us/102445).

### On Windows

1. Double-click **Start Jobcu.bat**. Windows usually shows it as **Start Jobcu**, without `.bat`,
   and gives its type as **Windows Batch File**. Don't open **Start Jobcu.command** next to it:
   that is the Mac start file, so Windows can't run it and asks which app should open it. If
   that question appears, close it and double-click **Start Jobcu**.
2. If Windows shows a protection warning and you trust this Jobcu download, choose **More info**,
   then **Run anyway**, if those options are offered. Otherwise see
   [Troubleshooting](troubleshooting.md#jobcu-will-not-open).
3. A command window opens. This is the text window that runs Jobcu. You do not need to type
   commands into it.

Microsoft describes this prompt in its [SmartScreen guidance for new apps](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/publish-first-app#step-6-handle-smartscreen-for-new-apps).
These operating-system instructions were checked on 2026-10-07; wording can vary by version.

### What happens next

On the first start, the text window may ask to install a free helper called **uv**.
It downloads the software Jobcu needs. Press **Return** on Mac or **any key** on Windows
when the launcher asks. You do not need to install Python yourself.

Wait while Jobcu prepares. The first start can take a few minutes. When it is ready, the
Jobcu page opens in your usual web browser. The address is `http://127.0.0.1:8765`;
this address opens the app on your own computer.

Keep the text window open while using Jobcu. You may minimize it, but closing it stops the
app. If the browser does not open, leave the text window running and type
`http://127.0.0.1:8765` into your browser's address bar.

On the first visit, Jobcu shows what it still needs: your AI and your two documents.

![On the first start, Jobcu asks for your AI and your two documents](../images/first-start.png)

Next, follow [Set up your keys](getting-your-keys.md), then [How to use Jobcu](first-search.md).

## Stop and reopen

When finished, close the text window that started Jobcu. On Mac, choose **Terminate** if
asked. Close the browser tab too. Closing only the browser tab leaves Jobcu running.

To use it again, open the same Jobcu folder and double-click the same start file. Your saved
keys, documents, settings and marked jobs remain on this computer; you do not need to repeat
setup every time.

## Update Jobcu

If you downloaded a ZIP:

1. Stop Jobcu as described above.
2. Download and unpack a new ZIP from the same GitHub page.
3. Keep the new folder in place of the older app folder and use its start file next time.
   You can remove the older app folder to avoid opening it by mistake.

Your keys, documents, settings and saved jobs are in a separate data folder, so replacing
the app folder keeps them. The ZIP version does not download app updates automatically.
Each time you start it, the text window reminds you to download a new ZIP when you want to
update and points to these steps. This reminder does not check whether a newer copy exists.

If you installed Jobcu with Git (below), the start file checks for updates each time it is
safe to do so. If it cannot update, it shows a warning and starts the version already installed.

### Install with Git instead (updates by itself)

A copy made with [Git](https://git-scm.com/downloads) updates itself each time you start Jobcu,
so you get every fix without downloading again. You don't need a GitHub account.

1. Install Git once. On Windows, type this in PowerShell and accept what it asks:
   `winget install --id Git.Git -e --source winget`. On a Mac, typing `git` in Terminal offers
   to install it.
2. In Terminal (Mac) or a new PowerShell window (Windows), type:

   ```bash
   git clone https://github.com/UtkuDenizAltiok/jobcu.git
   ```

   This creates a `jobcu` folder in your user folder.
3. Start Jobcu from that folder with the same start file as above. Each start checks for a newer
   Jobcu and updates the copy when it has no changes of your own.

If you used a ZIP copy before, delete its folder so you don't open it by mistake. Your keys,
documents and results are in the separate data folder and stay.

## Remove Jobcu

To start fresh while keeping settings and keys, use **Settings → Reset Jobcu data** instead.
See [reset scopes and what stays](first-search.md#clear-data-and-start-fresh).

Stop Jobcu first. Delete its application folder to remove the app. This keeps your personal
data in case you install Jobcu again.

If you also want to permanently erase your keys, documents and results, delete the separate
data folder. Its location is shown in **Jobcu → Settings → About**. The default location is
`~/Library/Application Support/Jobcu` on Mac or `%LOCALAPPDATA%/Jobcu` on Windows.
Deleting that folder cannot be undone through Jobcu.
