#!/usr/bin/env python3
"""
Reel Factory, simple app: write or pick an episode, edit the lines in a table,
click Make reel, then watch and download. Run:  python app.py
"""
import csv
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import gradio as gr

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import factory  # noqa: E402

EP_DIR = ROOT / "episodes"
CHAR_DIR = ROOT / "assets" / "characters"
COLS = factory.COLUMNS


# ---------------------------------------------------------------- helpers

def episodes():
    return sorted(p.name for p in EP_DIR.glob("*.csv"))


def load_rows(name):
    if not name:
        return []
    with open(EP_DIR / name, encoding="utf-8-sig") as f:
        return [[r.get(c, "") or "" for c in COLS] for r in csv.DictReader(f)]


def save_rows(name, rows):
    with open(EP_DIR / name, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for r in rows:
            r = [("" if v is None else str(v)) for v in list(r) + [""] * (len(COLS) - len(r))][:len(COLS)]
            if any(v.strip() for v in r):
                w.writerow(r)


def check_text(rows):
    parsed = [{c: (str(r[i]) if i < len(r) and r[i] is not None else "").strip() for i, c in enumerate(COLS)}
              for r in rows]
    problems = factory.compliance_report(parsed, factory.load_config())
    return "✅ Safety check passed: no return promises, gold-price note present." if not problems \
        else "⚠️ Fix before making the reel:\n" + "\n".join("• " + p for p in problems)


def file_name(number, title):
    slug = re.sub(r"[^a-z0-9]+", "_", (title or "episode").lower()).strip("_") or "episode"
    return f"ep{int(number or 1):02d}_{slug}.csv"


def set_keys(gemini, sarvam):
    if gemini:
        os.environ["GEMINI_API_KEY"] = gemini.strip()
    if sarvam:
        os.environ["SARVAM_API_KEY"] = sarvam.strip()


def characters_gallery():
    return [str(p) for p in sorted(CHAR_DIR.glob("*")) if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
            and not p.name.startswith(".")]


# ---------------------------------------------------------------- actions

def pick_episode(name):
    rows = load_rows(name)
    return rows, check_text(rows), name


def write_with_ai(idea, number, title, gemini, sarvam):
    set_keys(gemini, sarvam)
    if not idea.strip():
        return gr.update(), "Type the story idea first.", gr.update(), gr.update()
    if not os.environ.get("GEMINI_API_KEY") and not os.environ.get("ANTHROPIC_API_KEY"):
        return gr.update(), "Paste your Gemini key at the top first.", gr.update(), gr.update()
    name = file_name(number, title)
    try:
        factory.write_episode(idea, str(EP_DIR / name), factory.load_config())
    except SystemExit as e:
        return gr.update(), f"Could not write it: {e}", gr.update(), gr.update()
    except Exception as e:
        return gr.update(), f"Could not write it: {type(e).__name__}: {e}", gr.update(), gr.update()
    rows = load_rows(name)
    return rows, "✍️ Script written. Read it, change any line, then press Save.\n" + check_text(rows), \
        gr.update(choices=episodes(), value=name), name


def save_episode(rows, name, number, title):
    rows = rows.values.tolist() if hasattr(rows, "values") else rows
    name = name or file_name(number, title)
    save_rows(name, rows)
    return f"💾 Saved as {name}\n" + check_text(rows), gr.update(choices=episodes(), value=name), name


def upload_characters(files):
    if not files:
        return characters_gallery(), "Choose images first."
    done = []
    for f in files:
        src = Path(f if isinstance(f, str) else f.name)
        name = re.sub(r"\s*\(\d+\)", "", src.name)
        shutil.copy(src, CHAR_DIR / name)
        done.append(name)
    for c in CHAR_DIR.glob(".cut_*"):
        c.unlink()
    return characters_gallery(), "Added: " + ", ".join(done)


def make_reel(rows, name, hooks, voice, gemini, sarvam):
    set_keys(gemini, sarvam)
    if not name:
        yield "Pick or save an episode first.", None, None
        return
    rows = rows.values.tolist() if hasattr(rows, "values") else rows
    if rows:
        save_rows(name, rows)  # use exactly what is in the table
    cmd = [sys.executable, "-u", str(ROOT / "factory.py"), "make", str(EP_DIR / name)]
    if hooks:
        cmd += ["--variants", ",".join(hooks)]
    if voice != "auto":
        cmd += ["--voice", voice]
    log = f"▶ Making {name} …\n"
    yield log, None, None
    p = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    for line in p.stdout:
        log += line
        yield log, None, None
    p.wait()
    out = ROOT / "out" / Path(name).stem
    reels = sorted(out.glob("reel*.mp4"))
    files = [str(x) for x in sorted(out.glob("reel*.mp4")) + sorted(out.glob("reel*.srt"))
             + [out / "post_caption.txt"] if Path(x).exists()]
    if p.returncode != 0 or not reels:
        log += "\n❌ Not finished. If it says the Gemini limit was reached, wait 10 minutes and click Make reel again."
        yield log, None, files or None
        return
    log += "\n✅ Done! Watch it on the right and download below."
    yield log, str(reels[0]), files


# --------------------------------------------------------------------- UI

with gr.Blocks(title="Reel Factory") as demo:
    gr.Markdown("# 🏭 Reel Factory: Saas-Bahu aur Sona\nWrite an episode, check it, make the reel. No code needed.")
    with gr.Row():
        gemini_key = gr.Textbox(label="Gemini API key (for voices and AI writing)", type="password",
                                value=os.environ.get("GEMINI_API_KEY", ""))
        sarvam_key = gr.Textbox(label="Sarvam API key (optional)", type="password",
                                value=os.environ.get("SARVAM_API_KEY", ""))
    current = gr.State("")

    with gr.Tab("1 · Episode"):
        with gr.Row():
            pick = gr.Dropdown(choices=episodes(), label="Open an episode", value=None)
        gr.Markdown("**Or write a new one with AI:** type one sentence about the story.")
        with gr.Row():
            ep_no = gr.Number(label="Episode number", value=len(episodes()) + 1, precision=0, scale=1)
            ep_title = gr.Textbox(label="Short title", placeholder="rajesh ko pata chala", scale=2)
        idea = gr.Textbox(label="Story idea", placeholder="Rajesh finds out that Saas is secretly saving gold")
        write_btn = gr.Button("✍️ Write script with AI")
        gr.Markdown("**The script:** one row is one line of dialogue. Click a cell to change it. "
                    "`speaker`: saas / bahu / narrator · `mood`: shocked / angry / happy / thinking · "
                    "`visual`: saas / bahu / both / phone / machine / endcard")
        table = gr.Dataframe(headers=COLS, type="array", interactive=True, wrap=True, label="Script")
        with gr.Row():
            save_btn = gr.Button("💾 Save")
        status = gr.Textbox(label="Check", lines=3, interactive=False)

    with gr.Tab("2 · Characters"):
        gr.Markdown("Name images like `saas.png`, `bahu.png`, `saas_shocked.png`, `bahu_happy.png` …")
        gallery = gr.Gallery(value=characters_gallery(), label="Current characters", columns=6, height=260)
        uploads = gr.File(file_count="multiple", file_types=["image"], label="Add character images")
        up_btn = gr.Button("➕ Add images")
        up_msg = gr.Markdown()

    with gr.Tab("3 · Make reel"):
        with gr.Row():
            with gr.Column():
                hooks = gr.CheckboxGroup(["A", "B", "C"], value=["A"], label="Which opening hooks")
                voice = gr.Radio(["gemini", "sarvam", "edge", "auto"], value="gemini", label="Voices")
                make_btn = gr.Button("🎬 Make reel", variant="primary")
                log = gr.Textbox(label="Progress", lines=16, max_lines=30, autoscroll=True)
            with gr.Column():
                video = gr.Video(label="Your reel", height=640)
                files = gr.File(label="Download: reels, subtitles, caption", file_count="multiple")

    pick.change(pick_episode, pick, [table, status, current])
    write_btn.click(write_with_ai, [idea, ep_no, ep_title, gemini_key, sarvam_key], [table, status, pick, current])
    save_btn.click(save_episode, [table, current, ep_no, ep_title], [status, pick, current])
    up_btn.click(upload_characters, uploads, [gallery, up_msg])
    make_btn.click(make_reel, [table, current, hooks, voice, gemini_key, sarvam_key], [log, video, files])

if __name__ == "__main__":
    demo.queue().launch(share="--share" in sys.argv or "google.colab" in sys.modules or bool(os.environ.get("COLAB_RELEASE_TAG")),
                        allowed_paths=[str(ROOT)])
