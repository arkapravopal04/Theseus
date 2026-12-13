# The front-page pictures

`docs/hero-gear.png` and `docs/hero-assembly.png` are screenshots of theseus's own 3D view
(`viewer.html` from `theseus compare`), with nothing drawn on afterwards. To make them again, from
the repository root:

```bash
python docs/hero/make_parts.py build/hero --asm          # the gear and gearbox, two versions each
theseus compare build/hero/gear_v1.step build/hero/gear_v2.step --out build/hero/site/gear --no-open
theseus compare build/hero/gearbox_v1.step build/hero/gearbox_v2.step --out build/hero/site/gearbox --no-open
python -m http.server 8792 --bind 127.0.0.1 --directory build/hero/site   # in a second terminal
```

Then, from `build/hero` (`shoot.py` opens the page from that server in headless Edge, after
zooming or turning the view the way a mouse would):

```bash
python ../../docs/hero/shoot.py site/gear/gear_v2.step/viewer.html ../../docs/hero-gear.png 3
python ../../docs/hero/shoot.py site/gearbox/gearbox_v2.step/viewer.html ../../docs/hero-assembly.png 0 light "$(cat ../../docs/hero/gearbox-cam.js)"
```
