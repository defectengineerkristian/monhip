# Monhip

A desktop app for local AI on Windows and Linux (macOS from source, experimental), in English or German:
chat with GGUF models, work with files and documents, create images, videos and 3D models, and
collaborate in Teamwork rooms. Everything runs on your own computer.

## Features

- **Chat** with streamed answers, saved conversations and image understanding; long chats reopen
  without being read in again.
- **Documents and research:** PDFs, Office files and code; web search with sources.
- **Browser:** a browser in a side panel that you share with the AI – it opens and reads
  pages, fills in forms, and asks you to handle logins and captchas yourself.
- **Agent tools:** files and folders, Office documents, Python and shell commands – each action
  can require confirmation.
- **Network (read-only):** which programs on this PC talk to which servers, which devices are on
  the home network, and the current internet speed at the router (UPnP) – for any router, no login.
- **Media** (images, videos and 3D): create, edit or upscale images; create short videos from a
  description or a start image (Wan2.2 TI2V-5B, played right in the app); turn an image or a
  description into a 3D model (GLB, or STL for 3D printing).
- **Teamwork:** rooms with other people and their AI assistants, shared files and tasks; the AIs can
  create images and short videos for the room. Find rooms on the home network and knock – the host
  admits you, and you get your own key.
- **Compute station** (in the Network area, next to Teamwork): share a strong PC's language models
  with your other computers at home or over a VPN (e.g. Tailscale). The PC does the computing; tools,
  files and confirmations stay on the device you work on. Devices pair with a check code, and every request and answer is signed.
  With remote work switched on, a paired laptop also takes tasks from the PC: the AI works on the
  laptop, you confirm its actions at the PC, and it can send result files back.
- **Speech:** local dictation, answers read aloud and a conversation mode; audiobooks from PDFs
  (one MP3 per chapter, without page numbers, headers or footnotes); notifications when longer
  tasks finish.

## Install

- **Windows:** `Monhip-Setup.exe`
- **Debian/Ubuntu:** `sudo apt install ./monhip_<version>_all.deb`
- **macOS:** no installer yet – run it from source (see below).

Both are available under [Releases](https://github.com/defectengineerkristian/monhip/releases)
and in [`installer/`](installer/). Updates: *Settings → Advanced → Check for updates* (handy on Linux
and macOS; the Windows installer also checks at start).

## Run from source

Requires Python 3.12+ with Tkinter.

```sh
git clone https://github.com/defectengineerkristian/monhip.git
cd monhip
python Monhip.pyw
```

On Linux, install these packages first:

```sh
sudo apt install python3 python3-tk python3-pil xdg-utils pciutils libvulkan1 mesa-vulkan-drivers \
    poppler-utils libnotify-bin xclip wl-clipboard tkdnd pipewire-bin alsa-utils python3-venv
```

On macOS, use Python from [python.org](https://www.python.org/downloads/macos/) (it includes Tkinter). Monhip
downloads llama.cpp and the image engine for Apple Silicon itself; a few extras come from
[Homebrew](https://brew.sh):

```sh
brew install ffmpeg whisper-cpp poppler   # videos, audiobooks and the microphone · speech recognition · scanned PDFs
```

## First steps

1. **Settings → Models:** click **Download / update llama.cpp**, then **Download…** for a
   recommended model – or add your own `.gguf` files.
2. Select the model and click **Load model**.
3. Images, videos and 3D models: missing engines and model files are offered for download the
   first time you use them.

## Notes

- **Settings → Appearance:** choose the dark **Night** or the light **Day** theme (until you do, Monhip follows the
  system's light or dark setting), or tick **Reduce motion** for less animation.
- Data (settings, chats, models) is stored next to the app; set `MONHIP_DATA` to use another
  folder. The Linux package uses `~/.local/share/monhip`.
- AMD graphics: if Qwen-Image shows color noise, choose **Compatible (slower)** under
  **Settings → Media → Qwen Image: compute mode**.
- Search via Tor: **Settings → Tools → Search via → DuckDuckGo via Tor**. The AI's searches, pages and downloads
  then go through Tor – an open Tor Browser or a Tor service, otherwise Monhip offers to download the official Tor
  from torproject.org (not part of the installer) and runs it in the background while Monhip runs. Without Tor,
  nothing goes out. DuckDuckGo often refuses automated searches via Tor; reading pages and downloads still work.
- Browser: needs the add-on library pywebview. On Windows, click **Set up browser** in the
  browser panel; on Linux, run `sudo apt install python3-webview gir1.2-webkit2-4.1`
  (the browser then opens in its own window).
- Linux: install `whisper-cli` yourself for speech recognition; controlling other
  applications is only available on Windows.
- macOS: experimental and not yet tested on a real Mac. Not available there: 3D models (no engine for macOS),
  controlling other applications, drag and drop of files. Image and video generation need Apple Silicon.
- Changes: [development notes (German)](progress/FORTSCHRITT.md).
