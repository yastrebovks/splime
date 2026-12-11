"""Real Image decode → canvas paint → rerender → PNG export, without an engine."""

import base64
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import io
from pathlib import Path
from threading import Thread
import pytest
from PIL import Image
from playwright.sync_api import sync_playwright, expect
import spl.personal
from spl.personal.control import CONTENT_SECURITY_POLICY
import re

PAGE = r"""<!doctype html><meta charset="utf-8"><style>.task-mask-editor{position:relative;width:256px}.task-mask-editor img{display:block;width:100%}.task-mask-editor canvas{position:absolute;inset:0;width:100%;height:100%;opacity:.6;touch-action:none}</style><input type="file" id="studio-files"><button id="saved">Use saved rectangular input</button><button id="rerender">Render settings</button><main id="editor"></main><script type="module">
import {imageControls,bindMask} from '/console/local/task-images.js';
import {patchContent} from '/console/ui/patchContent.js';
import {TaskWorkspace} from '/console/local/task-workspace.js';
const w=new TaskWorkspace({}, {render,route:()=> 'studio/image.edit',owner:()=>1,owns:()=>true});w.selectTask('image.edit');Object.assign(w.options,{prompt:'Change the painted area',useMask:true,brushSize:20,brushTool:'paint'});
function render(){patchContent(document.querySelector('#editor'),imageControls('image.edit',w.options,w.imagePreview||(w.media[0]?.media_ref?'/personal/v1/media/'+w.media[0].media_ref:null),{}, {...w.maskSize,ready:w.maskReady}));bindMask(w);}
document.querySelector('#studio-files').onchange=e=>w.change(e.target);
document.querySelector('#saved').onclick=()=>{w.files=[];w.media=[{media_ref:'rectangle'}];w.imagePreview=null;w.maskData=null;w.maskSize=null;w.maskReady=false;render();};
document.querySelector('#rerender').onclick=render;
document.querySelector('#editor').onchange=e=>w.input(e.target);
document.querySelector('#editor').onclick=e=>{if(e.target.dataset.tm)w.action(e.target.dataset.tm);};
</script>"""

LAYOUT_PAGE = r"""<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/console/local/local.css"><link rel="stylesheet" href="/console/local/density.css"><body class="personal-density"><main class="local-stack" style="padding:16px"><div id="studio"></div></main><script type="module">
import {TaskWorkspace} from '/console/local/task-workspace.js';
const w=new TaskWorkspace({},{});w.selectTask('image.generate');w.profile='long';w.definitions=[{id:'image.generate',ready_profiles:['long'],profile_titles:{long:'My custom imported Flux with a very long descriptive model name and exact revision'},profile_execution:{long:{placement:'host',accelerator:'metal'}}}];document.querySelector('#studio').innerHTML=w.executor('image.generate');
</script>"""


@pytest.fixture
def mask_site(tmp_path):
    square = tmp_path / "square.png"
    rectangle = tmp_path / "rectangle.png"
    Image.new("RGB", (512, 512), "red").save(square)
    Image.new("RGB", (512, 256), "blue").save(rectangle)

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/":
                raw = PAGE.encode()
                kind = "text/html"
            elif self.path == "/layout":
                raw = LAYOUT_PAGE.encode()
                kind = "text/html"
            elif self.path == "/mask-module.js":
                raw = re.search(r'<script type="module">(.*?)</script>', PAGE, re.S).group(1).encode()
                kind = "text/javascript"
            elif self.path == "/layout-module.js":
                raw = re.search(r'<script type="module">(.*?)</script>', LAYOUT_PAGE, re.S).group(1).encode()
                kind = "text/javascript"
            elif self.path == "/mask-style.css":
                raw = re.search(r"<style>(.*?)</style>", PAGE, re.S).group(1).encode()
                kind = "text/css"
            elif self.path == "/personal/v1/media/rectangle":
                raw = rectangle.read_bytes()
                kind = "image/png"
            else:
                return super().do_GET()
            if kind == "text/html":
                document = raw.decode()
                module = "layout" if self.path == "/layout" else "mask"
                document = re.sub(
                    r'<script type="module">.*?</script>',
                    f'<script type="module" src="/{module}-module.js"></script>',
                    document,
                    flags=re.S,
                )
                document = re.sub(
                    r"<style>.*?</style>", '<link rel="stylesheet" href="/mask-style.css">', document, flags=re.S
                )
                raw = document.encode()
            self.send_response(200)
            self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(Path(spl.personal.__file__).parent))
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", square
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def exported(page):
    encoded = page.locator("canvas").evaluate("c=>c.toDataURL('image/png').split(',')[1]")
    return Image.open(io.BytesIO(base64.b64decode(encoded))).convert("RGB")


def test_painted_mask_loads_upload_and_saved_dimensions_and_survives_rerender(mask_site):
    url, square = mask_site
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        )
        try:
            page = browser.new_page()
            page.goto(url)
            for source, dimensions in [("upload", (512, 512)), ("saved", (512, 256))]:
                if source == "upload":
                    page.locator("#studio-files").set_input_files(square)
                else:
                    page.get_by_role("button", name="Use saved rectangular input").click()
                canvas = page.locator("canvas")
                expect(canvas).to_have_attribute("aria-busy", "false")
                assert canvas.evaluate("c=>[c.width,c.height]") == list(dimensions)
                page.get_by_label("Mask brush tool").select_option("paint")
                rect = canvas.bounding_box()
                page.mouse.click(rect["x"] + rect["width"] * 0.25, rect["y"] + rect["height"] * 0.5)
                image = exported(page)
                assert (
                    image.size == dimensions
                    and image.getpixel((128, dimensions[1] // 2)) == (255, 255, 255)
                    and image.getpixel((450, 40)) == (0, 0, 0)
                )
                page.get_by_role("button", name="Render settings").click()
                expect(canvas).to_have_attribute("aria-busy", "false")
                assert exported(page).tobytes() == image.tobytes()
                page.get_by_label("Mask brush tool").select_option("erase")
                page.mouse.click(rect["x"] + rect["width"] * 0.25, rect["y"] + rect["height"] * 0.5)
                assert exported(page).getpixel((128, dimensions[1] // 2)) == (0, 0, 0)
                for name, pixel in [("Fill mask", 255), ("Invert mask", 0), ("Clear mask", 0)]:
                    page.get_by_role("button", name=name, exact=True).click()
                    page.get_by_role("button", name="Render settings").click()
                    assert exported(page).size == dimensions and exported(page).getextrema() == ((pixel, pixel),) * 3
        finally:
            browser.close()


def test_studio_model_picker_fits_with_real_density_css_at_desktop_and_mobile(mask_site):
    url, _ = mask_site
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=True, executable_path="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        )
        try:
            page = browser.new_page()
            for width in (1440, 375):
                page.set_viewport_size({"width": width, "height": 1000})
                page.goto(url + "/layout")
                picker = page.get_by_label("Ready model")
                expect(picker).to_be_visible()
                bounds = picker.evaluate(
                    'e=>({control:e.getBoundingClientRect().toJSON(),card:e.closest("section").getBoundingClientRect().toJSON()})'
                )
                assert (
                    bounds["control"]["left"] >= bounds["card"]["left"]
                    and bounds["control"]["right"] <= bounds["card"]["right"]
                )
                picker.focus()
                assert picker.evaluate("e=>e===document.activeElement")
        finally:
            browser.close()
