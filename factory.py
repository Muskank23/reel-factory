#!/usr/bin/env python3
"""
Reel Factory: one episode sheet in, finished vertical reels out.

  python factory.py make episodes/ep01_washing_machine.csv
  python factory.py make "https://docs.google.com/spreadsheets/d/e/.../pub?output=csv"
  python factory.py write "Bahu saves for her daughter's school fees" --out episodes/ep02_school_fees.csv

For every hook variant (A, B, C...) in the sheet it renders one reel, so the
three openings can go out as Instagram Trial Reels. Each reel comes with a
separate .srt subtitles file and a ready-to-paste post caption.
"""
import argparse
import asyncio
import base64
import math
import random
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import wave
from array import array
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent
COLUMNS = ["beat", "variant", "speaker", "line", "tts", "visual", "caption", "seconds", "mood", "sfx"]
BUILTIN_VISUALS = {"saas", "bahu", "both", "phone", "machine", "endcard"}


# ----------------------------------------------------------------- helpers

def load_config():
    with open(ROOT / "config.json", encoding="utf-8") as f:
        return json.load(f)


def hex_rgb(h, a=255):
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("FFmpeg not found. Run:  pip install imageio-ffmpeg")


def run(cmd):
    p = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if p.returncode != 0:
        sys.exit("FFmpeg failed:\n" + p.stderr.decode("utf-8", "replace")[-1500:])


def wav_seconds(path):
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def safe_text(s):
    """Drop emoji and other characters most fonts cannot draw."""
    return "".join(ch for ch in s if ord(ch) <= 0xFFFF and not 0xFE00 <= ord(ch) <= 0xFE0F).strip()


# ------------------------------------------------------------------- fonts

def find_font(bold=True):
    names_bold = ["Poppins-Bold.ttf", "Poppins-SemiBold.ttf", "NirmalaB.ttf", "arialbd.ttf",
                  "Arial Bold.ttf", "DejaVuSans-Bold.ttf"]
    names_reg = ["Poppins-Medium.ttf", "Poppins-Regular.ttf", "Nirmala.ttf", "arial.ttf",
                 "Arial.ttf", "DejaVuSans.ttf"]
    wanted = names_bold if bold else names_reg
    dirs = [ROOT / "assets" / "fonts", Path("C:/Windows/Fonts"),
            Path.home() / "AppData/Local/Microsoft/Windows/Fonts",
            Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"),
            Path.home() / "Library/Fonts", Path("/usr/share/fonts")]
    for name in wanted:
        for d in dirs:
            if not d.exists():
                continue
            direct = d / name
            if direct.exists():
                return str(direct)
            if d == Path("/usr/share/fonts"):
                hits = list(d.rglob(name))
                if hits:
                    return str(hits[0])
    return None


class Fonts:
    def __init__(self):
        self.bold_path = find_font(True)
        self.reg_path = find_font(False) or self.bold_path
        self.cache = {}

    def get(self, size, bold=True):
        key = (size, bold)
        if key not in self.cache:
            path = self.bold_path if bold else self.reg_path
            self.cache[key] = ImageFont.truetype(path, size) if path else ImageFont.load_default(size)
        return self.cache[key]


# ------------------------------------------------------------ episode input

def read_episode(source):
    if source.startswith("http://") or source.startswith("https://"):
        with urllib.request.urlopen(source, timeout=30) as r:
            text = r.read().decode("utf-8-sig")
        name = "sheet_episode"
    else:
        path = Path(source)
        text = path.read_text(encoding="utf-8-sig")
        name = path.stem
    rows = []
    for raw in csv.DictReader(io.StringIO(text)):
        row = {k: (raw.get(k) or "").strip() for k in COLUMNS}
        if not row["line"] and not row["caption"]:
            continue
        row["beat"] = row["beat"].lower() or "scene"
        row["speaker"] = row["speaker"].lower() or "none"
        row["visual"] = row["visual"].lower() or ("endcard" if row["beat"] == "end" else "both")
        row["variant"] = row["variant"].upper()
        row["mood"] = row["mood"].lower()
        rows.append(row)
    if not rows:
        sys.exit("No rows found. Columns needed: " + ", ".join(COLUMNS))
    return name, rows


def variants_of(rows):
    tags = sorted({r["variant"] for r in rows if r["beat"] == "hook" and r["variant"]})
    return tags or [""]


def beats_for(rows, variant):
    hooks = [r for r in rows if r["beat"] == "hook" and r["variant"] in ("", variant)]
    rest = [r for r in rows if r["beat"] != "hook"]
    return hooks + rest


# -------------------------------------------------------------- compliance

def compliance_report(rows, cfg):
    rules = cfg["compliance"]
    problems = []
    for i, r in enumerate(rows, start=2):
        text = f"{r['line']} {r['caption']}".lower()
        for w in rules["blocked_words"]:
            if re.search(r"\b" + re.escape(w.lower()) + r"\b", text):
                problems.append(f"row {i}: blocked word '{w}' in: {r['line'] or r['caption']}")
    disclaimer = rules.get("required_disclaimer", "").lower()
    if disclaimer and not any(disclaimer in f"{r['line']} {r['caption']}".lower() for r in rows):
        problems.append(f"missing the gold-price note: '{rules['required_disclaimer']}'")
    return problems


# ------------------------------------------------------------------ voices

class Voice:
    def __init__(self, cfg, ffmpeg, workdir):
        self.cfg, self.ff, self.dir = cfg, ffmpeg, workdir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.edge_ok, self.gtts_ok = True, True
        engine = cfg.get("voice", {}).get("engine", "auto")
        self.sarvam_ok = bool(os.environ.get("SARVAM_API_KEY")) and engine in ("auto", "sarvam")
        self.gemini_ok = bool(os.environ.get("GEMINI_API_KEY")) and engine in ("auto", "gemini")
        self._gclient = None
        self._gdead, self._ghow, self._glast = set(), None, 0.0
        self.used = set()
        self.model_file = self.dir / "gemini_model.txt"
        forced = cfg.get("voice", {}).get("gemini_model_forced")
        locked = self.model_file.read_text().strip() if self.model_file.exists() else ""
        if forced and locked and forced != locked:  # a different model: old Gemini lines would not match
            for f in self.dir.glob("*_gemini_*.wav"):
                f.unlink()
            self.model_file.unlink()
            locked = ""
        self.locked_model = forced or locked

    def _timed_call(self, how, model, text, style, voice, vc):
        """One Gemini request, paced and with a hard time limit (the SDK can retry quietly for minutes)."""
        import concurrent.futures as cf
        import time
        gap = float(vc.get("gemini_min_gap_seconds", 21))
        wait = self._glast + gap - time.time()
        if wait > 0:
            print(f"      pacing Gemini's free tier: {wait:.0f} s", flush=True)
            time.sleep(wait)
        pool = cf.ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(self._gemini_call, how, model, text, style, voice, vc)
        try:
            return fut.result(timeout=float(vc.get("gemini_call_timeout_seconds", 75)))
        except cf.TimeoutError:
            raise TimeoutError("RESOURCE_EXHAUSTED: no answer in time, most likely the free-tier rate limit")
        finally:
            self._glast = time.time()
            pool.shutdown(wait=False, cancel_futures=True)

    def _save_gemini(self, raw, rate, tmp):
        if raw[:4] == b"RIFF":
            tmp.write_bytes(raw)
        else:  # headerless 16-bit mono PCM
            with wave.open(str(tmp), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(raw)
        return tmp

    def gemini(self, text, ch, mood, wav):
        """Expressive Gemini voice: the style line directs the acting (shocked, angry, warm...)."""
        import time
        from google import genai
        if self._gclient is None:
            self._gclient = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options={"timeout": 60000})
        vc = self.cfg.get("voice", {})
        style = ch.get("gemini_style", "natural Hindi with an Indian accent")
        mood_style = vc.get("moods", {}).get(mood, "")
        if mood_style:
            style = f"{style}; in this line: {mood_style}"
        voice = ch.get("gemini_voice", "Kore")
        tmp = wav.with_suffix(".gem.wav")

        def limited(e):
            m = str(e)
            return isinstance(e, TimeoutError) or "429" in m or "RESOURCE_EXHAUSTED" in m

        if self._ghow:  # a model already works in this run: keep it, and wait out rate limits
            model = vc["gemini_tts_model"]
            for attempt in range(5):
                try:
                    return self._save_gemini(*self._timed_call(self._ghow, model, text, style, voice, vc), tmp)
                except Exception as e:
                    if not limited(e) or attempt == 4:
                        raise
                    print(f"      Gemini is rate-limiting: waiting 60 s ({attempt + 1}/4)", flush=True)
                    time.sleep(60)

        if self.locked_model:  # keep every line of this episode on one model
            models = [self.locked_model]
        else:
            first = vc.get("gemini_tts_model", "gemini-3.8-flash-tts")
            models = [first] + [m for m in vc.get("gemini_fallback_models", []) if m != first]
        last, any_limited = None, False
        for model in models:
            if model in self._gdead:
                continue
            for how in ("interactions", "generate"):
                try:
                    out = self._save_gemini(*self._timed_call(how, model, text, style, voice, vc), tmp)
                    print(f"   Gemini voice: using {model} via {how}")
                    vc["gemini_tts_model"], self._ghow = model, how
                    self.model_file.write_text(model)
                    return out
                except Exception as e:
                    last = e
                    print(f"   {model} via {how}: {type(e).__name__}: {str(e)[:160]}")
                    if "API key" in str(e) or "PERMISSION_DENIED" in str(e):
                        raise
                    if limited(e):
                        any_limited = True
                        break  # this model is out of free quota for now: try the next model
            self._gdead.add(model)
        if any_limited:
            raise TimeoutError("RESOURCE_EXHAUSTED: every Gemini voice model tried is at its free limit")
        try:
            names = [m.name for m in self._gclient.models.list() if "tts" in m.name.lower()]
            print("   TTS models your key can use:", ", ".join(names) or "none listed")
            print("   Put one of them in config.json under voice.gemini_tts_model")
        except Exception:
            pass
        raise last or RuntimeError("no Gemini TTS model worked")

    def _gemini_call(self, how, model, text, style, voice, vc):
        if how == "interactions":
            kw = dict(model=model,
                      input=[{"type": "text", "text": text,
                              "annotations": [{"type": "speech_metadata", "style": style}]}],
                      response_format={"type": "audio"},
                      generation_config={"speech_config": [{"voice": voice}]})
            try:
                inter = self._gclient.interactions.create(api_version="v1beta", timeout=60, **kw)
            except TypeError:
                inter = self._gclient.interactions.create(timeout=60, **kw)
            au = inter.output_audio
            data = getattr(au, "data", None) or (au.get("data") if isinstance(au, dict) else None)
            mime = getattr(au, "mime_type", None) or (au.get("mime_type") if isinstance(au, dict) else "") or ""
        else:
            from google.genai import types
            resp = self._gclient.models.generate_content(
                model=model,
                contents=f"Read this Hindi line aloud. Delivery: {style}.\n\n{text}",
                config=types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)))))
            part = resp.candidates[0].content.parts[0].inline_data
            data, mime = part.data, part.mime_type or ""
        if not data:
            raise RuntimeError("no audio in the response")
        raw = base64.b64decode(data) if isinstance(data, str) else bytes(data)
        m = re.search(r"rate=(\d+)", mime)
        return raw, int(m.group(1)) if m else 24000

    def sarvam(self, text, ch, mp3):
        key = os.environ.get("SARVAM_API_KEY")
        vc = self.cfg.get("voice", {})
        body = {"text": text, "language_code": vc.get("language", "hi-IN"),
                "speaker": ch.get("sarvam_speaker", "priya"), "model": vc.get("sarvam_model", "bulbul:v3"),
                "pace": ch.get("sarvam_pace", 1.0), "speech_sample_rate": 44100}
        req = urllib.request.Request("https://api.sarvam.ai/text-to-speech", data=json.dumps(body).encode("utf-8"),
                                     headers={"api-subscription-key": key, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
        mp3.with_suffix(".sarvam.wav").write_bytes(base64.b64decode(data["audios"][0]))
        return mp3.with_suffix(".sarvam.wav")

    def speak(self, text, who, mood=""):
        """Returns a mono 44.1 kHz wav, or None when no voice engine is reachable."""
        if not text:
            return None
        ch = self.cfg["characters"].get(who, self.cfg["characters"]["narrator"])
        engine = "gemini" if self.gemini_ok else "sarvam" if self.sarvam_ok else "edge"
        key = hashlib.sha1(f"{engine}|{text}|{mood}|{json.dumps(ch, sort_keys=True)}|"
                           f"{json.dumps({k: v for k, v in self.cfg.get('voice', {}).items() if k in ('moods', 'language', 'sarvam_model')}, sort_keys=True)}".encode()).hexdigest()[:12]
        wav = self.dir / f"{who}_{engine}_{key}.wav"
        if wav.exists():
            return wav
        mp3 = wav.with_suffix(".mp3")
        if self.gemini_ok:
            try:
                src = self.gemini(text, ch, mood, wav)
                run([self.ff, "-y", "-i", str(src), "-ac", "1", "-ar", "44100", str(wav)])
                src.unlink(missing_ok=True)
                self.used.add(f"Gemini {self.cfg.get('voice', {}).get('gemini_tts_model', '')} (expressive)")
                return wav
            except ImportError:
                print("   Gemini voices need:  pip install -U google-genai ; trying the next voice")
                self.gemini_ok = False
            except Exception as e:
                limited = isinstance(e, TimeoutError) or "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e)
                if self._ghow or limited:
                    sys.exit("\nGemini's free-tier limit was reached part-way through. The lines already made are saved,"
                             "\nso just run the same command again in a few minutes and it continues from here."
                             "\n(Or add --voice sarvam to finish now with Sarvam voices.)")
                print(f"   Gemini voice failed ({type(e).__name__}: {str(e)[:500]}); trying the next voice")
                self.gemini_ok = False
        if self.sarvam_ok:
            try:
                src = self.sarvam(text, ch, mp3)
                run([self.ff, "-y", "-i", str(src), "-ac", "1", "-ar", "44100", str(wav)])
                src.unlink(missing_ok=True)
                self.used.add(f"Sarvam {self.cfg.get('voice', {}).get('sarvam_model', 'bulbul:v3')} (Indian voices)")
                return wav
            except urllib.error.HTTPError as e:
                print(f"   Sarvam refused the request ({e.code}): {e.read().decode('utf-8', 'replace')[:300]}")
                self.sarvam_ok = False
            except Exception as e:
                print(f"   Sarvam unavailable ({type(e).__name__}); trying edge-tts")
                self.sarvam_ok = False
        if self.edge_ok:
            try:
                import edge_tts

                async def go():
                    c = edge_tts.Communicate(text, ch["voice"], rate=ch["rate"], pitch=ch["pitch"])
                    await asyncio.wait_for(c.save(str(mp3)), timeout=40)
                asyncio.run(go())
                self.used.add("edge-tts (Microsoft neural voices)")
            except Exception as e:  # offline, blocked or voice name changed
                print(f"   edge-tts unavailable ({type(e).__name__}); trying gTTS")
                self.edge_ok = False
                mp3.unlink(missing_ok=True)
        if not mp3.exists() and self.gtts_ok:
            try:
                from gtts import gTTS
                gTTS(text, lang="hi", timeout=20).save(str(mp3))
                self.used.add("gTTS (single Hindi voice)")
            except Exception as e:
                print(f"   gTTS unavailable ({type(e).__name__}); this reel will be silent")
                self.gtts_ok = False
                mp3.unlink(missing_ok=True)
        if not mp3.exists() or mp3.stat().st_size < 500:
            mp3.unlink(missing_ok=True)
            return None
        run([self.ff, "-y", "-i", str(mp3), "-ac", "1", "-ar", "44100", str(wav)])
        mp3.unlink(missing_ok=True)
        return wav


# ---------------------------------------------------------- placeholder art

def placeholder_character(kind, path):
    """A simple stand-in until you drop in your own 3D character images."""
    W, H = 640, 1240
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    skin = (198, 139, 89, 255)
    if kind == "saas":
        cloth, accent, hair = (142, 27, 58, 255), (242, 193, 78, 255), (160, 160, 160, 255)
    else:
        cloth, accent, hair = (31, 122, 77, 255), (242, 193, 78, 255), (27, 27, 27, 255)
    d.polygon([(170, 470), (470, 470), (580, 1240), (60, 1240)], fill=cloth)          # body
    d.polygon([(170, 470), (300, 470), (520, 1240), (420, 1240)], fill=accent)        # pallu / dupatta
    d.rounded_rectangle((270, 400, 370, 480), 30, fill=skin)                          # neck
    d.ellipse((190, 150, 450, 430), fill=skin)                                        # face
    d.chord((180, 120, 460, 360), 180, 360, fill=hair)                                # hair
    if kind == "saas":
        d.ellipse((280, 60, 360, 140), fill=hair)                                     # bun
        for x in (250, 340):
            d.ellipse((x, 270, x + 60, 320), outline=(60, 40, 20, 255), width=7)      # glasses
        d.line((310, 295, 340, 295), fill=(60, 40, 20, 255), width=6)
        d.arc((275, 350, 365, 400), 200, 340, fill=(90, 40, 30, 255), width=7)        # stern mouth
    else:
        d.rounded_rectangle((430, 250, 470, 640), 18, fill=hair)                      # braid
        d.ellipse((313, 228, 327, 242), fill=(200, 20, 40, 255))                      # bindi
        d.ellipse((265, 285, 285, 305), fill=(40, 30, 20, 255))
        d.ellipse((355, 285, 375, 305), fill=(40, 30, 20, 255))
        d.arc((275, 320, 365, 390), 20, 160, fill=(120, 40, 40, 255), width=7)        # smile
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)


def keep_main_blob(im):
    """Drop stray bits left after a cut-out (floor shadows, a watermark in the corner)."""
    a = im.getchannel("A")
    sw, sh = max(1, im.width // 8), max(1, im.height // 8)
    px = a.resize((sw, sh), Image.BILINEAR).point(lambda v: 255 if v > 128 else 0).load()
    seen, best = bytearray(sw * sh), []
    for y in range(sh):
        for x in range(sw):
            if px[x, y] and not seen[y * sw + x]:
                seen[y * sw + x] = 1
                stack, comp = [(x, y)], []
                while stack:
                    cx, cy = stack.pop()
                    comp.append((cx, cy))
                    for nx, ny in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                        if 0 <= nx < sw and 0 <= ny < sh and not seen[ny * sw + nx] and px[nx, ny]:
                            seen[ny * sw + nx] = 1
                            stack.append((nx, ny))
                if len(comp) > len(best):
                    best = comp
    if not best:
        return im
    mask = Image.new("L", (sw, sh), 0)
    mp = mask.load()
    for x, y in best:
        mp[x, y] = 255
    mask = mask.filter(ImageFilter.MaxFilter(5)).resize(im.size, Image.NEAREST)
    im.putalpha(ImageChops.multiply(a, mask))
    return im


def load_character(path, kind):
    p = ROOT / path
    if not p.exists():
        placeholder_character(kind, p)
        print(f"   made a placeholder for {kind}: replace {path} with your own character image")
    im = Image.open(p).convert("RGBA")
    if im.getextrema()[3][0] == 255:  # no transparency: cut the character out of its background
        cut = p.with_name(f".cut_{p.stem}_{int(p.stat().st_mtime)}.png")
        if cut.exists():
            im = Image.open(cut).convert("RGBA")
        else:
            try:
                from rembg import remove  # AI cut-out, clean edges and no halo
                im = remove(im).convert("RGBA")
                print(f"   cut out {kind} with rembg")
            except Exception:
                w, h = im.size  # simple fallback: lift a plain background from the corners
                for xy in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
                    ImageDraw.floodfill(im, xy, (0, 0, 0, 0), thresh=60)
            im = keep_main_blob(im)
            bbox = im.getbbox()
            if bbox:
                im = im.crop(bbox)
            im.save(cut)
    return im


# ------------------------------------------------------------------- audio

SR = 44100
VOICE_DELAY = 0.15   # seconds of room for a whoosh before the line starts


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        n, ch = w.getnframes(), w.getnchannels()
        data = array("h", w.readframes(n))
    return array("h", data[::ch]) if ch > 1 else data


def write_wav(path, floats):
    out = array("h", (int(max(-1.0, min(1.0, v)) * 32767) for v in floats))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(out.tobytes())


def synth_sfx():
    """Small sound effects made in code, so there is nothing to download or license."""
    rnd = random.Random(7)
    fx = {}
    n = int(0.45 * SR)  # whoosh: swept, filtered noise
    y, out = 0.0, []
    for i in range(n):
        env = math.sin(math.pi * i / n) ** 2
        y += (0.02 + 0.22 * env) * (rnd.uniform(-1, 1) - y)
        out.append(y * env * 1.6)
    fx["whoosh"] = out
    n = int(1.2 * SR)  # dhum: the TV-serial drama hit
    ph, out = 0.0, []
    for i in range(n):
        t = i / SR
        ph += 2 * math.pi * (48 + 55 * math.exp(-9 * t)) / SR
        click = rnd.uniform(-1, 1) * math.exp(-180 * t) * 0.5
        out.append(math.sin(ph) * math.exp(-3.0 * t) + click)
    for delay, g in ((0.16, 0.35), (0.32, 0.15)):
        d = int(delay * SR)
        for i in range(len(out) - 1, d - 1, -1):
            out[i] += out[i - d] * g
    fx["dhum"] = out
    n = int(0.8 * SR)  # ding: coins
    fx["ding"] = [0.55 * math.sin(2 * math.pi * 1568 * i / SR) * math.exp(-6 * i / SR)
                  + 0.4 * math.sin(2 * math.pi * 2093 * i / SR) * math.exp(-7 * i / SR)
                  + 0.2 * math.sin(2 * math.pi * 3136 * i / SR) * math.exp(-9 * i / SR) for i in range(n)]
    n = int(0.12 * SR)  # pop: sticker
    ph, out = 0.0, []
    for i in range(n):
        t = i / SR
        ph += 2 * math.pi * (1300 - 6000 * t) / SR
        out.append(math.sin(ph) * math.exp(-28 * t))
    fx["pop"] = out
    return fx


SFX_GAIN = {"whoosh": 0.30, "dhum": 0.55, "ding": 0.35, "pop": 0.40}


def envelope(voice, fps):
    """Loudness of the line, one value per video frame, used to make the speaker move."""
    if not voice:
        return []
    win = SR // fps
    raw = []
    for k in range(0, len(voice), win):
        chunk = voice[k:k + win]
        raw.append(math.sqrt(sum(v * v for v in chunk) / max(1, len(chunk))))
    top = sorted(raw)[int(len(raw) * 0.95)] or 1
    env, prev = [], 0.0
    for v in raw:
        x = min(1.0, v / top)
        prev = x if x > prev else prev * 0.7
        env.append(prev)
    return env


# ----------------------------------------------------------- motion helpers

def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def ease_out(x):
    x = clamp(x)
    return 1 - (1 - x) ** 3


def ease_back(x):
    x = clamp(x)
    c1 = 1.70158
    return 1 + (c1 + 1) * (x - 1) ** 3 + c1 * (x - 1) ** 2


def paste_clip(canvas, img, x, y):
    x, y = int(round(x)), int(round(y))
    l, t = max(0, x), max(0, y)
    r, b = min(canvas.width, x + img.width), min(canvas.height, y + img.height)
    if r > l and b > t:
        canvas.alpha_composite(img.crop((l - x, t - y, r - x, b - y)), (l, t))


def faded(img, alpha):
    if alpha >= 0.999:
        return img
    out = img.copy()
    out.putalpha(img.getchannel("A").point(lambda a: int(a * alpha)))
    return out


class Sprite:
    def __init__(self, img, x, y, role, enter=(0, 0), overlay=None):
        self.img, self.x, self.y, self.role = img, x, y, role
        self.enter, self.overlay = enter, overlay
        self.phase = random.random() * 6.28


class Scene:
    def __init__(self, bg, sprites, bubble, sticker, entering, drama, zoom_in):
        self.bg, self.sprites, self.bubble, self.sticker = bg, sprites, bubble, sticker
        self.entering, self.drama, self.zoom_in = entering, drama, zoom_in

    def render(self, t, amp, dur, T, W, H):
        canvas = self.bg.copy()
        for sp in self.sprites:
            e = ease_out(t / 0.32) if self.entering else 1.0
            x = sp.x + (1 - e) * sp.enter[0]
            y = sp.y + (1 - e) * sp.enter[1]
            if sp.role in ("speaker", "listener", "solo"):
                y += 4 * math.sin(2 * math.pi * 0.45 * T + sp.phase)          # breathing
            if sp.role in ("speaker", "solo"):
                y -= 16 * amp                                                  # talking bounce
            img = faded(sp.img, e if self.entering else 1.0)
            paste_clip(canvas, img, x, y)
            if sp.overlay:
                sp.overlay(canvas, x, y, t)
        if self.bubble:
            img, bx, by = self.bubble
            s = ease_back((t - 0.05) / 0.25)
            if s > 0.01:
                if s < 0.995:
                    img = img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))), Image.BILINEAR)
                    paste_clip(canvas, img, bx + self.bubble[0].width * (1 - s) / 2,
                               by + self.bubble[0].height * (1 - s))
                else:
                    paste_clip(canvas, img, bx, by)
        if self.sticker:
            img, cx, cy = self.sticker
            p = (t - 0.35) / 0.3
            if p > 0:
                s = ease_back(p)
                ang = 4 + 10 * (1 - ease_out(p)) * math.sin(p * 18)
                im2 = img.rotate(ang, resample=Image.BICUBIC, expand=True)
                if s < 0.995:
                    im2 = im2.resize((max(1, int(im2.width * s)), max(1, int(im2.height * s))), Image.BILINEAR)
                paste_clip(canvas, im2, cx - im2.width / 2, cy - im2.height / 2)
        # camera: slow drift, a punch-in and shake on dramatic lines
        prog = t / max(dur, 0.01)
        z = 1.02 + (0.03 * prog if self.zoom_in else 0.03 * (1 - prog))
        sx = sy = 0.0
        if self.drama and t < 0.45:
            z += 0.06 * (1 - ease_out(t / 0.3))
            a = 16 * (1 - t / 0.45)
            sx, sy = a * math.sin(t * 95), a * math.cos(t * 71)
        w, h = W / z, H / z
        cx = clamp(W / 2 + sx, w / 2, W - w / 2)
        cy = clamp(H / 2 + sy, h / 2, H - h / 2)
        frame = canvas.resize((W, H), Image.BILINEAR, box=(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))
        return frame.convert("RGB")


# ------------------------------------------------------------- the renderer

class Renderer:
    def __init__(self, cfg, fonts, episode_label):
        self.cfg, self.f = cfg, fonts
        v, b = cfg["video"], cfg["brand"]
        self.W, self.H = v["width"], v["height"]
        self.b = {k: hex_rgb(x) for k, x in b.items() if str(x).startswith("#")}
        self.series = b["series_title"]
        self.label = episode_label
        self.phone_cfg = cfg.get("phone", {})
        self.char_cache = {}
        self.bg_img = None
        for name in ("home.png", "home.jpg", "background.png", "background.jpg"):
            p = ROOT / "assets" / "backgrounds" / name
            if p.exists():
                self.bg_img = Image.open(p).convert("RGBA")
                break
        self._room = None

    # --- characters, with optional moods: saas_shocked.png, bahu_happy.png ...
    def char_img(self, kind, mood=""):
        key = (kind, mood)
        if key not in self.char_cache:
            base = self.cfg["characters"][kind]["image"]
            path = base
            if mood:
                folder = (ROOT / base).parent
                want = f"{Path(base).stem}_{mood}".lower()
                found = []
                if folder.exists():
                    found = sorted((p for p in folder.iterdir()
                                    if p.is_file() and not p.name.startswith(".")
                                    and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
                                    and want in p.name.lower()),
                                   key=lambda p: (p.stem.lower() != want, len(p.name)))
                if found:
                    path = str(found[0].relative_to(ROOT))
                    print(f"   {kind} looks {mood}: {found[0].name}")
                else:
                    print(f"   no {want}.png in {folder.relative_to(ROOT)}, so {kind} keeps the normal face here")
            self.char_cache[key] = load_character(path, kind)
        return self.char_cache[key]

    def char_sprite(self, kind, mood, cx, height, role, enter):
        src = self.char_img(kind, mood)
        s = height / src.height
        img = src.resize((max(1, int(src.width * s)), int(height)), Image.LANCZOS)
        if role == "listener":
            img = faded(img, 0.55)
        floor = int(self.H * 0.97)
        return Sprite(img, cx - img.width / 2, floor - img.height, role, enter)

    # --- background
    def room(self):
        if self._room is not None:
            return self._room
        W, H = self.W, self.H
        if self.bg_img:
            s = max(W / self.bg_img.width, H / self.bg_img.height)
            im = self.bg_img.resize((int(self.bg_img.width * s) + 1, int(self.bg_img.height * s) + 1))
            l, t = (im.width - W) // 2, (im.height - H) // 2
            im = im.crop((l, t, l + W, t + H))
        else:
            im = Image.new("RGBA", (W, H))
            d = ImageDraw.Draw(im)
            top, bot = (247, 233, 214), (236, 211, 178)
            for y in range(H):
                k = y / H
                d.line((0, y, W, y), fill=tuple(int(top[i] + (bot[i] - top[i]) * k) for i in range(3)) + (255,))
            d.rectangle((0, int(H * 0.74), W, H), fill=(196, 152, 110, 255))
            d.rectangle((0, int(H * 0.74) - 14, W, int(H * 0.74)), fill=(160, 112, 72, 255))
            d.rounded_rectangle((640, 560, 960, 900), 18, fill=(214, 235, 245, 255), outline=(150, 110, 70, 255), width=14)
            d.line((800, 560, 800, 900), fill=(150, 110, 70, 255), width=10)
            d.rounded_rectangle((110, 600, 330, 780), 10, fill=(242, 193, 78, 255), outline=(120, 80, 40, 255), width=10)
        d = ImageDraw.Draw(im)
        text = f"{self.series}  ·  {self.label}"
        font = self.f.get(40)
        w = d.textlength(text, font=font)
        x0, y0 = (W - w) / 2 - 36, 96
        d.rounded_rectangle((x0, y0, x0 + w + 72, y0 + 76), 38, fill=self.b["violet"])
        d.text((x0 + 36, y0 + 14), text, font=font, fill=self.b["gold"])
        self._room = im
        return im

    # --- props
    def machine_sprite(self, cx, top):
        prop = ROOT / "assets" / "props" / "machine.png"
        if prop.exists():
            p = Image.open(prop).convert("RGBA")
            s = 760 / p.height
            p = p.resize((int(p.width * s), 760), Image.LANCZOS)
            return Sprite(p, cx - p.width / 2, top, "prop", (-500, 0))
        im = Image.new("RGBA", (700, 860), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        ox, oy = 80, 80
        x0, y0, x1, y1 = ox, oy, ox + 540, oy + 700
        d.rounded_rectangle((x0 + 10, y0 + 16, x1 + 10, y1 + 16), 46, fill=(0, 0, 0, 60))
        d.rounded_rectangle((x0, y0, x1, y1), 46, fill=(250, 250, 252, 255), outline=(190, 190, 200, 255), width=6)
        d.rectangle((x0 + 6, y0 + 110, x1 - 6, y0 + 118), fill=(210, 210, 220, 255))
        for i, col in enumerate([(91, 33, 182, 255), (242, 193, 78, 255), (60, 180, 120, 255)]):
            d.ellipse((x0 + 50 + i * 70, y0 + 36, x0 + 92 + i * 70, y0 + 78), fill=col)
        mx = ox + 270
        d.ellipse((mx - 190, y0 + 200, mx + 190, y0 + 580), fill=(200, 205, 215, 255))
        d.ellipse((mx - 150, y0 + 240, mx + 150, y0 + 540), fill=(120, 170, 220, 255))
        d.ellipse((mx - 90, y0 + 300, mx + 20, y0 + 410), fill=(170, 205, 240, 255))
        d.rounded_rectangle((x1 - 120, y0 - 40, x1 + 110, y0 + 50), 24, fill=(220, 38, 38, 255))
        d.text((x1 - 90, y0 - 30), "NAYI!", font=self.f.get(52), fill=(255, 255, 255, 255))
        return Sprite(im, cx - ox - 270, top - oy, "prop", (-600, 0))

    def phone_sprite(self):
        pc = self.phone_cfg
        w, h = 600, 1120
        im = Image.new("RGBA", (w + 40, h + 40), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((14, 20, w + 14, h + 20), 70, fill=(0, 0, 0, 70))
        d.rounded_rectangle((0, 0, w, h), 70, fill=(30, 18, 53, 255))
        sx0, sy0, sx1, sy1 = 28, 40, w - 28, h - 40
        d.rounded_rectangle((sx0, sy0, sx1, sy1), 50, fill=(248, 245, 255, 255))
        f3 = self.f.get(38, bold=False)
        d.text((sx0 + 44, sy0 + 60), pc.get("title", "Mera Sona"), font=self.f.get(54), fill=self.b["violet"])
        d.text((sx0 + 44, sy0 + 150), pc.get("label", "Jama"), font=f3, fill=(90, 80, 110, 255))
        d.rounded_rectangle((sx0 + 44, sy0 + 340, sx1 - 44, sy0 + 420), 40, fill=self.b["gold"])
        pf, pt = self.f.get(36), safe_text(pc.get("daily", "₹100 roz · auto-save"))
        d.text(((sx0 + sx1 - d.textlength(pt, font=pf)) / 2, sy0 + 358), pt, font=pf, fill=self.b["ink"])
        d.text((sx0 + 44, sy0 + 516), pc.get("progress", "8 mahine pure"), font=f3, fill=(90, 80, 110, 255))
        d.text((sx0 + 44, sy1 - 70), pc.get("note", "Bhaav badalta rehta hai"),
               font=self.f.get(32, bold=False), fill=(110, 100, 130, 255))
        amount = int(re.sub(r"\D", "", str(pc.get("amount", "24000"))) or 0)
        big = self.f.get(96)
        bar_w = sx1 - sx0 - 88

        def overlay(canvas, x, y, t):
            k = ease_out((t - 0.3) / 1.1)
            dd = ImageDraw.Draw(canvas)
            dd.text((x + sx0 + 44, y + sy0 + 196), f"₹{int(amount * k):,}", font=big, fill=self.b["ink"])
            dd.rounded_rectangle((x + sx0 + 44, y + sy0 + 470, x + sx0 + 44 + bar_w, y + sy0 + 500), 15,
                                 fill=(220, 207, 250, 255))
            if k > 0.02:
                dd.rounded_rectangle((x + sx0 + 44, y + sy0 + 470, x + sx0 + 44 + int(bar_w * k), y + sy0 + 500),
                                     15, fill=self.b["violet"])
            coins = int(9 * k + 0.5)
            cx = x + w / 2
            for i in range(coins):
                cy = y + sy0 + 860 - i * 34
                dd.ellipse((cx - 110, cy, cx + 110, cy + 70), fill=(201, 150, 40, 255))
                dd.ellipse((cx - 110, cy - 10, cx + 110, cy + 60), fill=self.b["gold"])

        return Sprite(im, self.W / 2 - w / 2, 640, "prop", (0, 700), overlay)

    # --- text layers
    def wrap(self, d, text, font, maxw):
        words, lines, cur = text.split(), [], ""
        for w in words:
            t = (cur + " " + w).strip()
            if d.textlength(t, font=font) <= maxw:
                cur = t
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return lines

    def bubble(self, speaker, text, tail_x):
        text = safe_text(text)
        if not text:
            return None
        im = Image.new("RGBA", (self.W, 760), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        narr = speaker in ("narrator", "none")
        font = self.f.get(62)
        lines = self.wrap(d, text, font, 860)
        lh = 82
        x0, y0 = 70, 236
        x1, y1 = self.W - 70, y0 + 70 + lh * len(lines) + 20
        fill = self.b["dark"] if narr else (255, 255, 255, 250)
        ink = self.b["gold"] if narr else self.b["ink"]
        d.rounded_rectangle((x0 + 8, y0 + 12, x1 + 8, y1 + 12), 44, fill=(0, 0, 0, 50))
        d.rounded_rectangle((x0, y0, x1, y1), 44, fill=fill)
        if not narr:
            tx = max(x0 + 80, min(x1 - 80, tail_x))
            d.polygon([(tx - 40, y1 - 2), (tx + 40, y1 - 2), (tx + 10, y1 + 70)], fill=fill)
            ch = self.cfg["characters"].get(speaker, {})
            name = ch.get("name", "")
            if name:
                nf = self.f.get(40)
                nw = d.textlength(name, font=nf)
                d.rounded_rectangle((x0 + 40, y0 - 34, x0 + 80 + nw, y0 + 30), 30,
                                    fill=hex_rgb(ch.get("color", "#5B21B6")))
                d.text((x0 + 60, y0 - 26), name, font=nf, fill=(255, 255, 255, 255))
        for i, ln in enumerate(lines):
            w = d.textlength(ln, font=font)
            d.text(((self.W - w) / 2, y0 + 50 + i * lh), ln, font=font, fill=ink)
        box = im.getbbox()
        return (im.crop(box), box[0], box[1]) if box else None

    def sticker(self, text):
        text = safe_text(text)
        if not text:
            return None
        font = self.f.get(64)
        w = int(ImageDraw.Draw(Image.new("RGBA", (10, 10))).textlength(text, font=font))
        s = Image.new("RGBA", (w + 100, 130), (0, 0, 0, 0))
        d = ImageDraw.Draw(s)
        d.rounded_rectangle((6, 10, w + 94, 124), 34, fill=(0, 0, 0, 60))
        d.rounded_rectangle((0, 0, w + 88, 114), 34, fill=self.b["gold"])
        d.text((44, 18), text, font=font, fill=self.b["ink"])
        return (s, self.W / 2, 1640)

    def endcard(self, caption):
        W, H = self.W, self.H
        im = Image.new("RGBA", (W, H), self.b["dark"])
        glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        g = ImageDraw.Draw(glow)
        for r in range(620, 0, -40):
            g.ellipse((W / 2 - r, 820 - r, W / 2 + r, 820 + r), fill=(91, 33, 182, 18))
        im.alpha_composite(glow)
        d = ImageDraw.Draw(im)
        parts = [safe_text(p) for p in caption.split("|")]
        head = parts[0] if parts else ""
        cta = parts[1] if len(parts) > 1 else ""
        small = " ".join(parts[2:]) if len(parts) > 2 else ""
        f48 = self.f.get(48)
        d.text(((W - d.textlength(self.series, font=f48)) / 2, 300), self.series, font=f48, fill=(229, 221, 247, 255))
        y = 520
        f92 = self.f.get(92)
        for ln in self.wrap(d, head, f92, 900):
            d.text(((W - d.textlength(ln, font=f92)) / 2, y), ln, font=f92, fill=self.b["gold"])
            y += 118
        cta_sprite = None
        if cta:
            f = self.f.get(84)
            w = d.textlength(cta, font=f)
            pill = Image.new("RGBA", (int(w) + 140, 170), (0, 0, 0, 0))
            pd = ImageDraw.Draw(pill)
            pd.rounded_rectangle((0, 0, int(w) + 120, 160), 80, fill=self.b["gold"])
            pd.text((60, 30), cta, font=f, fill=self.b["ink"])
            cta_sprite = (pill, W / 2 - 10, y + 170)
            y += 330
        f = self.f.get(40, bold=False)
        for ln in self.wrap(d, small, f, 880):
            d.text(((W - d.textlength(ln, font=f)) / 2, y + 120), ln, font=f, fill=(229, 221, 247, 255))
            y += 56
        return im, cta_sprite

    # --- one scene per beat
    def scene(self, beat, prev, index):
        vis, spk, mood = beat["visual"], beat["speaker"], beat.get("mood", "")
        entering = prev is None or prev["visual"] != vis
        drama = bool(re.search(r"\?!|!!|!\?", beat["line"])) or mood in ("shocked", "angry")
        if vis == "endcard":
            bg, cta = self.endcard(beat["caption"] or beat["line"])
            return Scene(bg, [], None, cta, entering, True, True)
        W = self.W
        sprites, tail_x = [], W // 2

        def role(kind):
            return "speaker" if spk == kind else "listener"

        def m(kind):
            return mood if spk == kind else ""

        if vis in ("saas", "bahu"):
            sprites.append(self.char_sprite(vis, m(vis), W / 2, 1280, "solo", (0, 160)))
        elif vis == "both":
            sprites.append(self.char_sprite("saas", m("saas"), 300, 1180 if spk == "saas" else 1080,
                                            role("saas"), (-420, 0)))
            sprites.append(self.char_sprite("bahu", m("bahu"), 780, 1180 if spk == "bahu" else 1080,
                                            role("bahu"), (420, 0)))
            tail_x = 300 if spk == "saas" else 780
        elif vis == "phone":
            sprites.append(self.phone_sprite())
        else:
            prop = ROOT / "assets" / "props" / f"{vis}.png"
            if vis != "machine" and prop.exists():
                p = Image.open(prop).convert("RGBA")
                s = 900 / p.height
                p = p.resize((int(p.width * s), 900), Image.LANCZOS)
                sprites.append(Sprite(p, W * 0.36 - p.width / 2, 760, "prop", (-600, 0)))
            else:
                sprites.append(self.machine_sprite(int(W * 0.36), 900))
            if spk in ("saas", "bahu"):
                sprites.append(self.char_sprite(spk, m(spk), W * 0.76, 1060, "speaker", (400, 0)))
                tail_x = int(W * 0.76)
        bubble = self.bubble(spk, beat["line"], tail_x)
        sticker = self.sticker(beat["caption"]) if beat["caption"] else None
        if sticker and vis == "phone":  # keep the phone screen readable
            sticker = (sticker[0], sticker[1], 1838)
        return Scene(self.room(), sprites, bubble, sticker, entering, drama, index % 2 == 0)


# ------------------------------------------------------------------- video

def srt_time(t):
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def pick_sfx(beat, prev, index):
    if beat.get("sfx"):
        names = [x.strip().lower() for x in beat["sfx"].split(",") if x.strip()]
        return [(n, 0.0) for n in names if n != "none"]
    fx = []
    if index > 0 and prev and prev["visual"] != beat["visual"]:
        fx.append(("whoosh", 0.0))
    if re.search(r"\?!|!!|!\?", beat["line"]) or beat.get("mood") in ("shocked", "angry") or beat["visual"] == "endcard":
        fx.append(("dhum", 0.05))
    if beat["visual"] == "phone":
        fx.append(("ding", 1.3))
    if beat["caption"] and beat["visual"] != "endcard":
        fx.append(("pop", 0.35))
    return fx


def make(source, cfg, only=None, skip_check=False):
    ff = ffmpeg_exe()
    name, rows = read_episode(source)
    side = Path(source).with_suffix(".json") if not source.startswith("http") else None
    if side and side.exists():  # per-episode settings, e.g. what the phone screen shows
        extra = json.loads(side.read_text(encoding="utf-8"))
        for k, val in extra.items():
            if isinstance(val, dict):
                cfg.setdefault(k, {}).update(val)
            else:
                cfg[k] = val
        print(f"Episode settings: {side.name}")
    problems = compliance_report(rows, cfg)
    if problems:
        print("Compliance check found problems:")
        for p in problems:
            print("  -", p)
        if not skip_check:
            sys.exit("Fix the sheet, or rerun with --skip-check if a person has approved it.")
    else:
        print("Compliance check: passed (no return promises, gold-price note present)")

    m = re.search(r"ep0*(\d+)", name, re.I)
    label = f"Ep {m.group(1)}" if m else "Episode"
    out = ROOT / "out" / name
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    v = cfg["video"]
    W, H, fps = v["width"], v["height"], v["fps"]
    spf = SR // fps

    voice = Voice(cfg, ff, work / "voice")
    render = Renderer(cfg, Fonts(), label)
    sfx = synth_sfx()
    music = None
    track = next(iter(sorted((ROOT / "assets" / "music").glob("*.mp3"))), None)
    if track:
        mw = work / "music.wav"
        run([ff, "-y", "-i", str(track), "-ac", "1", "-ar", str(SR), str(mw)])
        music = read_wav(mw)

    made = []
    for variant in variants_of(rows):
        if only and variant and variant not in only:
            continue
        tag = f"_{variant}" if variant else ""
        print(f"\nReel{tag}: planning")
        beats = beats_for(rows, variant)
        plan = []
        for i, beat in enumerate(beats):
            spoken = beat["tts"] or beat["line"]
            if beat["speaker"] not in ("none", ""):
                print(f"   voice {i + 1}/{len(beats)}: {beat['speaker']} {beat['line'][:40]}", flush=True)
            wavp = voice.speak(spoken, beat["speaker"], beat.get("mood", "")) if beat["speaker"] not in ("none", "") else None
            vo = read_wav(wavp) if wavp else None
            if vo:
                dur = VOICE_DELAY + len(vo) / SR + v["pad_seconds"]
            elif beat["line"] and beat["speaker"] != "none":
                dur = 0.42 * len(beat["line"].split()) + 0.8
            else:
                dur = v["silent_beat_seconds"]
            if beat["seconds"]:
                dur = max(dur, float(beat["seconds"]))
            n = max(1, round(dur * fps))
            plan.append((beat, n, vo))

        # audio: voices + sound effects (+ music), mixed in code
        total = sum(n for _, n, _ in plan) * spf
        mix = [0.0] * total
        pos = 0
        for i, (beat, n, vo) in enumerate(plan):
            if vo:
                # level every line the same: about -18 dB RMS, peaks under -1 dB
                rms = math.sqrt(sum(x * x for x in vo) / len(vo)) / 32768.0 or 1e-6
                peak = max(abs(x) for x in vo) / 32768.0 or 1e-6
                g = min(0.125 / rms, 0.89 / peak)
                off = pos + int(VOICE_DELAY * SR)
                for k, s_ in enumerate(vo):
                    if off + k < total:
                        mix[off + k] += s_ / 32768.0 * g
            for fxname, at in pick_sfx(beat, plan[i - 1][0] if i else None, i):
                clip_ = sfx.get(fxname)
                if not clip_:
                    continue
                g = SFX_GAIN.get(fxname, 0.4)
                off = pos + int(at * SR)
                for k, s_ in enumerate(clip_):
                    if off + k < total:
                        mix[off + k] += s_ * g
            pos += n * spf
        if music:
            g = v["music_volume"]
            fade = SR
            for k in range(total):
                f_ = min(1.0, (total - k) / fade)
                mix[k] += music[k % len(music)] / 32768.0 * g * f_
        top = max(abs(x) for x in mix) or 1.0
        if top > 0.95:  # never clip: scale the whole mix down if a sound effect lands on a loud word
            k_ = 0.95 / top
            mix = [x * k_ for x in mix]
        audio = work / f"audio{tag}.wav"
        write_wav(audio, mix)

        # video: every frame drawn, piped straight into FFmpeg
        silent = work / f"video{tag}.mp4"
        enc = subprocess.Popen([ff, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                                "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264",
                                "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", str(silent)],
                               stdin=subprocess.PIPE)
        cues, T = [], 0.0
        for i, (beat, n, vo) in enumerate(plan):
            scene = render.scene(beat, plan[i - 1][0] if i else None, i)
            env = envelope(vo, fps)
            lag = int(VOICE_DELAY * fps)
            dur = n / fps
            for k in range(n):
                a = env[k - lag] if vo and 0 <= k - lag < len(env) else 0.0
                enc.stdin.write(scene.render(k / fps, a, dur, T + k / fps, W, H).tobytes())
            if beat["line"]:
                who = cfg["characters"].get(beat["speaker"], {}).get("name", "")
                cues.append((T, T + dur, f"{who}: {beat['line']}" if who else beat["line"]))
            print(f"   beat {i + 1}: {beat['visual']:<8} {dur:4.1f}s  {beat['line'][:50]}")
            T += dur
        enc.stdin.close()
        if enc.wait() != 0:
            sys.exit("FFmpeg could not encode the frames.")

        reel = out / f"reel{tag}.mp4"
        run([ff, "-y", "-i", str(silent), "-i", str(audio), "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
             "-shortest", str(reel)])
        srt = out / f"reel{tag}.srt"
        srt.write_text("\n".join(f"{k}\n{srt_time(a)} --> {srt_time(b)}\n{txt}\n"
                                 for k, (a, b, txt) in enumerate(cues, 1)), encoding="utf-8")
        made.append((reel, srt, T))

    end = next((r for r in rows if r["beat"] == "end"), None)
    hook_lines = [r["line"] for r in rows if r["beat"] == "hook"]
    caption = (f"{cfg['brand']['series_title']} · {label}\n\n"
               f"{hook_lines[0] if hook_lines else ''}\n\n"
               f"{chr(10).join(x.strip() for x in end['caption'].split('|')) if end else ''}\n\n"
               "#SaasBahu #Bachat #SonaBachao #Microdrama #HindiReels")
    (out / "post_caption.txt").write_text(caption, encoding="utf-8")

    print("\nDone:")
    for reel, srt, t in made:
        print(f"   {reel.relative_to(ROOT)}  ({t:.1f}s)  +  {srt.name}")
    print(f"   {(out / 'post_caption.txt').relative_to(ROOT)}")
    if voice.used:
        print("   voices: " + ", ".join(sorted(voice.used)))
    else:
        print("   voices: none reachable, so the reels are silent. Check your internet and rerun.")


# ------------------------------------------------------------- AI writer

WRITER_PROMPT = """You write 25-30 second Hindi (Hinglish) microdrama reels for the Instagram series
"{series}". Characters: saas (mother-in-law, sceptical, funny) and bahu (daughter-in-law,
calm, smart saver), plus an optional narrator. The brand, HabitGold, lets people save in
digital gold from Rs 10 a day and sell anytime, money goes to their bank.

Episode idea: {idea}

Rules:
- 80% story, 20% brand: HabitGold appears only near the end.
- Never promise returns, profit or guaranteed gains. Say saved (jama kiya), never earned.
- The end card caption must include: "Kahani kaalpanik hai. Sone ka bhaav badalta rehta hai."
- Write 3 different hook beats (variant A, B, C) of at most 8 words each, then 5-7 scene beats,
  then one end beat with a cliffhanger for the next episode and "Comment SONA".
- "line" is Roman-script Hinglish for subtitles; "tts" is the same line in Devanagari for the voice,
  with numbers written as Hindi words.
- visual is one of: saas, bahu, both, phone, machine, endcard (or a prop name).
- caption is an optional 2-5 word sticker. For the end beat, caption is three parts split by "|":
  next-episode title | Comment SONA | the disclaimer.

Return only JSON: {{"rows": [{{"beat": "hook|scene|end", "variant": "A|B|C|", "speaker":
"saas|bahu|narrator|none", "line": "...", "tts": "...", "visual": "...", "caption": "...",
"seconds": ""}}]}}"""


def write_episode(idea, out_path, cfg):
    prompt = WRITER_PROMPT.format(series=cfg["brand"]["series_title"], idea=idea)
    if os.environ.get("GEMINI_API_KEY"):
        from google import genai
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        resp = client.models.generate_content(model=cfg["writer"]["gemini_model"], contents=prompt,
                                              config={"response_mime_type": "application/json"})
        text = resp.text
    elif os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic
        msg = anthropic.Anthropic().messages.create(model=cfg["writer"]["anthropic_model"], max_tokens=3000,
                                                    messages=[{"role": "user", "content": prompt}])
        text = msg.content[0].text
    else:
        sys.exit("Set GEMINI_API_KEY (free tier) or ANTHROPIC_API_KEY to use the writer.")
    m = re.search(r"\{.*\}", text, re.S)
    data = json.loads(m.group(0) if m else text)
    rows = data["rows"] if isinstance(data, dict) else data
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: str(r.get(k, "") or "") for k in COLUMNS})
    print(f"Wrote {out_path}  ({len(rows)} beats). Read it, edit if needed, then:")
    print(f"   python factory.py make {out_path}")
    _, parsed = read_episode(str(out_path))
    for p in compliance_report(parsed, cfg):
        print("   check:", p)


# --------------------------------------------------------------------- CLI

def main():
    ap = argparse.ArgumentParser(description="Reel Factory: sheet in, voiced reels + subtitles out.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make", help="render reels from an episode CSV or a published Google Sheet CSV link")
    mk.add_argument("source")
    mk.add_argument("--variants", help="only these hook variants, e.g. A or A,C")
    mk.add_argument("--skip-check", action="store_true", help="render even if the compliance check fails")
    mk.add_argument("--voice", choices=["auto", "gemini", "sarvam", "edge"], help="force one voice engine")
    mk.add_argument("--gemini-model", help="use this Gemini TTS model for every line (old Gemini lines are redone)")
    wr = sub.add_parser("write", help="draft a new episode CSV with an AI model")
    wr.add_argument("idea")
    wr.add_argument("--out", required=True)
    args = ap.parse_args()
    cfg = load_config()
    if args.cmd == "make":
        only = set(args.variants.upper().split(",")) if args.variants else None
        if args.voice:
            cfg.setdefault("voice", {})["engine"] = args.voice
        if args.gemini_model:
            cfg.setdefault("voice", {})["gemini_model_forced"] = args.gemini_model
            cfg["voice"]["gemini_tts_model"] = args.gemini_model
        make(args.source, cfg, only, args.skip_check)
    else:
        write_episode(args.idea, args.out, cfg)


if __name__ == "__main__":
    main()
