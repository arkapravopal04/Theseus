const x = r.left + r.width * 0.5, y = r.top + r.height * 0.5;
const o = {bubbles: true, cancelable: true, pointerId: 1, pointerType: 'mouse', button: 0, buttons: 1};
const drag = (x0, y0, dx, dy, extra) => {
  c.dispatchEvent(new PointerEvent('pointerdown', {...o, ...extra, clientX: x0, clientY: y0}));
  for (let i = 1; i <= 10; i++) c.dispatchEvent(new PointerEvent('pointermove', {...o, ...extra, clientX: x0 + dx * i / 10, clientY: y0 + dy * i / 10}));
  c.dispatchEvent(new PointerEvent('pointerup', {...o, ...extra, buttons: 0, clientX: x0 + dx, clientY: y0 + dy}));
};
drag(x, y, 200, 0, {});
drag(x, y, r.width * 0.2, -r.height * 0.05, {shiftKey: true});
for (let i = 0; i < 2; i++) c.dispatchEvent(new WheelEvent('wheel', {deltaY: -120, clientX: x, clientY: y, bubbles: true, cancelable: true}));
