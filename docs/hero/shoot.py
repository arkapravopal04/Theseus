"""Copy a theseus viewer.html with a small script that zooms in once it's ready, then screenshot
it with headless Edge. Usage: python shoot.py VIEWER.html OUT.png ZOOM_TICKS [theme] [extra js]"""
import os, subprocess, sys, tempfile
src, out, ticks = sys.argv[1], sys.argv[2], int(sys.argv[3])
theme = sys.argv[4] if len(sys.argv) > 4 else "light"
extra = sys.argv[5] if len(sys.argv) > 5 else ""
html = open(src, encoding="utf-8").read()
inject = f"""<script>
localStorage.setItem('theseus-theme', '{theme}');
document.documentElement.dataset.theme = '{theme}';
(function wait() {{
  if (!window.theseusReady) return setTimeout(wait, 50);
  const c = document.querySelector('#stage canvas'), r = c.getBoundingClientRect();
  for (let i = 0; i < {ticks}; i++) c.dispatchEvent(new WheelEvent('wheel', {{deltaY: -120,
    clientX: r.left + r.width * 0.5, clientY: r.top + r.height * 0.5, bubbles: true, cancelable: true}}));
  {extra}
}})();
</script></body>"""
copy = os.path.join(os.path.dirname(src), "_shot.html")
open(copy, "w", encoding="utf-8").write(html.replace("</body>", inject, 1))
edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
with tempfile.TemporaryDirectory() as prof:  # noqa
    subprocess.run([edge, "--headless=new", f"--user-data-dir={prof}", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
                    "--ignore-gpu-blocklist", "--hide-scrollbars", "--window-size=1500,860",
                    "--force-device-scale-factor=2", "--virtual-time-budget=15000",
                    f"--screenshot={os.path.abspath(out).replace('/', os.sep)}", "http://127.0.0.1:8792/" + os.path.relpath(copy, "site").replace(os.sep, "/")], timeout=120)
os.remove(copy)
print("saved", out, os.path.getsize(out))
