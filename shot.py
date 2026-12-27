"""Pictures of the settings for a look, not part of the project."""
import sys, os, time
sys.path[:0]=["tests","tests/fakes"]
from pathlib import Path
import tempfile
from conftest import Server
from playwright.sync_api import sync_playwright
from test_ui import setting, ready
from fake_sites import Site, html
site=Site({"/": html("Llama news", links=[(f"/p{n}", f"Page number {n}") for n in range(40)]), **{f"/p{n}": html(f"Page {n}", f"Something about {n}.") for n in range(30)}})
s=Server(Path(tempfile.mkdtemp()),["--model","echo"],env={"LLM_CRAWL_PAUSE":"0.1","LLM_TOP_LIST":"http://127.0.0.1:9/none","LLM_FETCH_ALLOW_PRIVATE":site.host})
with sync_playwright() as p:
    b=p.chromium.launch()
    for name,width,dark in (("phone",390,False),("dark",390,True),("wide",1100,False)):
        c=b.new_context(viewport={"width":width,"height":1500},color_scheme="dark" if dark else "light",device_scale_factor=1,service_workers="block",bypass_csp=True); pg=c.new_page(); pg.goto(s.url+"/")
        ready(pg)
        setting(pg,"#toolsBtn"); time.sleep(1); pg.click("#webSearch summary"); time.sleep(1)
        if name=="phone":
            pg.screenshot(path="shots/start.png"); pg.click("#webBuild"); time.sleep(1)
            s.post("/api/search",json={"add":{"url":site.url}}); s.post("/api/search",json={"add":{"url":"https://127.0.0.1:9/"}}); time.sleep(8)
            pg.reload(); ready(pg); setting(pg,"#toolsBtn"); time.sleep(1); pg.click("#webSearch summary"); time.sleep(1)
        pg.screenshot(path=f"shots/{name}.png")
        pg.evaluate("document.querySelector('#webSites').scrollIntoView()"); time.sleep(.3); pg.screenshot(path=f"shots/{name}2.png")
s.stop()
import base64
for f in sorted(os.listdir("shots")):
    if f.endswith(".png"):
        t=base64.b64encode(open("shots/"+f,"rb").read()).decode()
        for i in range(0,len(t),4000): print("IMG",f,t[i:i+4000])
