# Monhip

A desktop app for local AI on Windows and Linux (macOS from source, experimental), in English or German.
Models, chats and files stay on your own computer.

## Features

- **Chat** with GGUF models – including images, PDFs, Office files and code. A slider sets how much the model thinks,
  with the levels it actually supports. Long chats reopen without being read in again.
- **Web:** search with sources (optionally via Tor) and a browser in the side panel that you share with the AI.
- **Tools** for files, Office documents, Python, shell, Git, connected devices, the home network and for decompiling
  programs (EXE, DLL …) – each action can require your confirmation.
- **Media:** create, edit and upscale images, make short videos and 3D models (GLB, STL).
- **Speech:** dictation, answers read aloud, conversation mode, audiobooks from PDFs.
- **Experimental mode:** let a model change through mutation and selection, and watch what happens.
- **Teamwork:** rooms with other people and their AIs, with shared files and tasks.
- **Compute station:** use a strong PC's models from your other computers.
- **Connections:** both work at home, over a VPN, or directly and encrypted over the Internet without one.

## Install

Download from [Releases](https://github.com/defectengineerkristian/monhip/releases):

- **Windows:** run `Monhip-Setup.exe`
- **Debian/Ubuntu:** `sudo apt install ./monhip_<version>_all.deb`
- **macOS:** run from source (below)

Then open **Settings → Models**: click **Download / update llama.cpp**, download a recommended model or add your own
`.gguf` files, and click **Load model**. Everything else (images, videos, speech …) is offered for download when you
first use it.

## Run from source

Requires Python 3.12+ with Tkinter (on macOS from [python.org](https://www.python.org/downloads/macos/)).

```sh
git clone https://github.com/defectengineerkristian/monhip.git
cd monhip
python Monhip.pyw
```

Install these packages first:

```sh
# Linux
sudo apt install python3 python3-tk python3-pil xdg-utils pciutils libvulkan1 mesa-vulkan-drivers \
    poppler-utils libnotify-bin xclip wl-clipboard tkdnd pipewire-bin alsa-utils python3-venv
# macOS (optional: videos, audiobooks, speech recognition, scanned PDFs)
brew install ffmpeg whisper-cpp poppler
```

## Good to know

- Settings, chats and models are stored next to the app, with the Linux package in `~/.local/share/monhip`.
  `MONHIP_DATA` sets another folder.
- Images with color noise or wrong colors (some AMD cards): **Settings → Media → Compute mode for images →
  Compatible (slower)**.
- Linux: the browser panel needs `sudo apt install python3-webview gir1.2-webkit2-4.1`, speech recognition needs
  `whisper-cli`.
- Direct connections are off until you switch them on. The free PeerJS service and Cloudflare help the computers find
  each other and see their IP addresses; some routers block such connections, then use a VPN.
- Controlling other applications works on Windows only; 3D models are not available on macOS.
- Changes: [development notes (German)](progress/FORTSCHRITT.md)
