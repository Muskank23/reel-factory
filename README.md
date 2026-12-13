# Reel Factory: Saas-Bahu aur Sona

One episode sheet in, finished Instagram reels out. Each run gives you:

- **3 reels** (`reel_A.mp4`, `reel_B.mp4`, `reel_C.mp4`), one per hook, ready to test as Instagram Trial Reels
- a **separate subtitles file** for each (`reel_A.srt` …)
- a ready-to-paste **post caption** (`post_caption.txt`)

Every reel is 1080×1920 and about 30 seconds long, with Hindi AI voices, speech bubbles, stickers and an end card. Every frame is animated:

- **Characters:** slide in, breathe, and bounce in time with their own voice while speaking. The listener fades back.
- **Text:** speech bubbles and stickers pop in.
- **Camera:** drifts slowly, and punches in and shakes on dramatic lines (`?!`).
- **The phone:** its savings amount counts up as the coins stack.
- **Sound effects:** a TV-serial "dhum" on drama, a whoosh between scenes, a ding on the coins and a pop on stickers. All of them are made in code, so there's nothing to license.

```
Sheet row → compliance check → Hindi AI voice → scene frames → zoom + audio → reel.mp4 + reel.srt
```

## The simple app (no code)

```
python app.py
```

This opens a page in your browser with three tabs:
1. **Episode:** open an episode, or type one sentence and click **Write script with AI**. Edit any line in the table, then **Save**. A safety check runs on every save.
2. **Characters:** upload your character and expression images.
3. **Make reel:** choose hooks A/B/C and the voice, then click **Make reel**. Watch the progress, play the reel and download the reels, subtitles and caption.

On Colab, use `Reel_Factory_App.ipynb`, which prints a link to the app.

## Setup (once, about 5 minutes)

1. Install Python 3.10 or newer from python.org (on Windows, tick "Add Python to PATH").
2. Open a terminal in this folder and run:

```
pip install -r requirements.txt
```

FFmpeg comes inside the `imageio-ffmpeg` package, so there's nothing else to install.

## Make the first episode

```
python factory.py make episodes/ep01_washing_machine.csv
```

On Windows, use `py` instead of `python` if `python` isn't found. The reels appear in `out/ep01_washing_machine/`.

To make only one hook version (faster):

```
python factory.py make episodes/ep01_washing_machine.csv --variants A
```

## Making the next episode

The characters, faces, voices, look and safety check are shared, so a new episode only needs a new sheet:

1. **Write it:** `python factory.py write "your idea" --out episodes/ep03_name.csv`, or copy an existing sheet and edit it.
2. **Review it:** read the CSV and fix any line.
3. **Optional settings:** add `episodes/ep03_name.json` to set what this episode's phone screen shows (see `ep02_saas_ka_pehla_10.json`).
4. **Make it:** `python factory.py make episodes/ep03_name.csv`, which gives you 3 reels, subtitles and a caption.

Two episodes are included: **Ep 1 "Machine kahan se aayi?"** and **Ep 2 "Saas ka pehla ₹10"**, which picks up from Ep 1's cliffhanger.

## The episode sheet

One row is one beat of the reel. You can edit the CSV in Excel or Google Sheets.

| column | what to put |
|---|---|
| `beat` | `hook`, `scene` or `end` |
| `variant` | `A`, `B`, `C` for the three hooks; leave blank for shared beats |
| `speaker` | `saas`, `bahu`, `narrator` or `none` |
| `line` | Hinglish text for the speech bubble and subtitles |
| `tts` | the same line in Devanagari, which makes the Hindi voice sound natural (optional) |
| `visual` | `saas`, `bahu`, `both`, `phone`, `machine`, `endcard`, or any prop name (see below) |
| `caption` | short sticker text; for the end beat use `next episode | Comment SONA | disclaimer` |
| `seconds` | minimum length of the beat (optional) |
| `mood` | `shocked`, `angry`, `happy`, `thinking` …: uses `saas_shocked.png` etc. if you have it (optional) |
| `sfx` | override sound effects: `dhum`, `whoosh`, `ding`, `pop` or `none` (optional) |

**Run it straight from Google Sheets:** File → Share → Publish to web → choose the sheet → CSV, then copy the link and run:

```
python factory.py make "https://docs.google.com/spreadsheets/d/e/.../pub?output=csv"
```

## Make it look like your characters (3D)

The first run draws simple placeholder characters. To use your own 3D characters:

1. Generate `Saas` and `Bahu` images (full body, front view, plain light background) in Gemini or any image tool.
2. Save them as `assets/characters/saas.png` and `assets/characters/bahu.png`. The background is cut out automatically: with `pip install "rembg[cpu]"` installed you get clean AI cut-outs, otherwise a simple version that works best on a plain background.
3. Optional extras:
   - **A room background:** `assets/backgrounds/home.png`, which replaces the drawn room.
   - **A product image:** `assets/props/machine.png`, which replaces the drawn washing machine. Any `assets/props/<name>.png` can be used as a `visual`.
   - **Background music:** `assets/music/<anything>.mp3`, mixed in quietly. Use royalty-free music only.

Voices, colours and character names are set in `config.json`.

## Expressions (the biggest upgrade)

Make 2–3 extra images of each character with the same look but a different face, and name them like this:

```
assets/characters/saas_shocked.png   saas_angry.png   saas_thinking.png
assets/characters/bahu_happy.png
```

A beat with `mood = shocked` then uses `saas_shocked.png`. If an image is missing, the normal one is used.

Prompt idea: *"Same character as the reference image, same clothes and style, full body, front view, plain light background, now with a shocked face, hand on cheek."*

## Music

Leave the reel without music and add a trending sound inside Instagram when you post it, at low volume. Trending audio helps reach. Or put a royalty-free `.mp3` in `assets/music/`.

## Voices

The factory tries these in order:

1. **Gemini expressive voices.** These act each line: shocked, angry, warm, thinking. The acting comes from the `mood` column, and each character's personality ("a strict but loving 60-year-old saas from a small town…") is set in `config.json` (`gemini_style`, `gemini_voice`). Get a free API key at aistudio.google.com → Get API key, then:
   ```
   set GEMINI_API_KEY=your_key          (Windows)
   export GEMINI_API_KEY=your_key       (Mac/Linux, Colab: see the notebook)
   ```
   You can change how each mood is acted under `voice.moods` in `config.json`.

   **Free limits:** requests are spaced about 21 seconds apart. If a model is at its free limit, the next model in `gemini_fallback_models` is tried. Once a model has voiced a line, the whole episode stays on that model, so the voices always match. To pick a model yourself, use `--gemini-model gemini-2.5-flash-preview-tts`; Gemini lines from another model are then redone.
2. **Sarvam Bulbul.** Natural Indian voices, with less acting. Set `SARVAM_API_KEY` (dashboard.sarvam.ai) and the factory uses it when there's no Gemini key, or set `"engine": "sarvam"` in `config.json` to always use it.
3. **edge-tts**, then **gTTS.** Free fallbacks.

With no internet at all, the reel is still made, but silent. The last line of every run says which voices were used.

## Compliance check (runs before every render)

The render stops if a line or sticker contains a blocked word (returns, profit, guaranteed, munafa …), or if the gold-price note ("Sone ka bhaav badalta rehta hai") is missing. You can edit the word list in `config.json`. A person still watches each reel before it's posted; `--skip-check` exists only for a reel a person has already approved.

## Write new episodes with AI (optional)

You need a free Gemini API key from Google AI Studio (or an Anthropic key).

```
set GEMINI_API_KEY=your_key          (Windows)
export GEMINI_API_KEY=your_key       (Mac/Linux)
python factory.py write "Bahu saves for her daughter's school fees" --out episodes/ep02_school_fees.csv
```

The AI writes 3 hooks, the scenes and the end card in the sheet format above. Read the result, edit it if needed, then run `make` on it.

Fonts: Poppins (SIL Open Font License, see `assets/fonts/OFL.txt`).

## What it can't do yet

Characters don't move their lips. For the 2–3 most important shots, an image-to-video tool (Gemini, Kling) can animate your character image into a short clip. That's the next upgrade.

## Next steps (not built yet)

- **Auto-post** approved reels with the Instagram publishing API.
- **Pull 24-hour insights** (views, shares, SONA comments) back into the sheet.
- **Flag winners automatically** for sequels and regional rewrites.
