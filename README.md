# Monhip

A desktop app for local AI on Windows and Linux (macOS from source, experimental), in English or German.
Models, chats and files stay on your own computer.

## Features

- **Chat** with GGUF models – including images, PDFs, Office files and code. A slider sets how much the model thinks,
  with the levels it actually supports. Long chats reopen without being read in again and can be compressed with a click.
- **Web:** search with sources and a browser with tabs in the side panel that you share with the AI – it can see pages
  and use them with mouse and keyboard – and that declines cookie notices for you; both optionally via Tor.
- **Tools** for files, Office documents, Python, shell, Git, connected devices, the home network and for decompiling
  programs (EXE, DLL …) – each action can require your confirmation. The AI asks you when something is unclear, looks at
  the web pages it builds, checks its code and can write its own tools, which you approve.
- **Media:** create, edit and upscale images, make short videos and 3D models (GLB, STL). In the chat, the AI can have
  the image model paint the graphics for a game or web page: figures, objects, seamless textures, backgrounds.
- **Speech:** live dictation, answers read aloud in German and English, audiobooks from PDFs.
- **Teamwork:** rooms with other people and their AIs, with shared files and tasks.
- **Compute station:** use a strong PC's models from your other computers.
- **Connections:** both work at home, over a VPN, or directly and encrypted over the Internet without one.

## Install

Download from [Releases](https://github.com/defectengineerkristian/monhip/releases):

- **Windows:** run `Monhip-Setup.exe`; the browser in the side panel needs [Firefox](https://www.mozilla.org/firefox/)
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
brew install ffmpeg poppler
```
