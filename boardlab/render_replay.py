"""Export a recorded BoardLab viewer to MP4 using Playwright, Chromium and FFmpeg."""
import argparse
import json
from pathlib import Path
import subprocess
import shutil
import tempfile
from playwright.sync_api import sync_playwright


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run",type=Path)
    parser.add_argument("--browser",help="Path to installed Chromium, Edge or Chrome")
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    run=args.run.resolve()
    events=json.loads((run/"timeline.json").read_text(encoding="utf-8"))
    assert events,"Timeline is empty"
    if args.out.exists(): raise FileExistsError(args.out)
    with tempfile.TemporaryDirectory() as temp,sync_playwright() as pw:
        browser=pw.chromium.launch(executable_path=args.browser,headless=True)
        page=browser.new_page(viewport={"width":1280,"height":900})
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.goto((run/"viewer.html").as_uri())
        page.wait_for_function("document.querySelectorAll('#events button').length === "+str(len(events)))
        page.locator("#follow").uncheck()
        for i,event in enumerate(events):
            page.locator("#events button").nth(i).click()
            if event["asset"]:
                page.wait_for_function("document.getElementById('image').complete && document.getElementById('image').naturalWidth > 0")
            if event["data"]:
                assert page.locator("#chart polyline").count()>0,"Missing chart"
            assert page.locator("#title").inner_text()==event["title"]
            page.screenshot(path=str(Path(temp)/f"{i:05}.png"))
        page.locator("#play").click()
        page.wait_for_function("Number(document.querySelector('#seek').value)>0")
        browser.close()
        if errors: raise RuntimeError(errors)
        subprocess.run([shutil.which("ffmpeg") or "ffmpeg","-hide_banner","-loglevel","error","-n",
                        "-framerate","1.5","-i",str(Path(temp)/"%05d.png"),"-vf","fps=24",
                        "-c:v","libx264","-preset","fast","-crf","21","-pix_fmt","yuv420p",
                        "-movflags","+faststart",str(args.out)],check=True)

if __name__=="__main__":
    main()
