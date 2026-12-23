// Water tanks: how full each tank is (% to two decimals), the litres in it, and a PNG picture of it.
//
// This is the action of the openHAB rule "water-tanks" (JS Scripting). It is managed from
// homeAI/openHAB: edit this file, then run `python3.14 scripts/water_tanks.py apply`.
// Edits made in the openHAB UI are overwritten by the next apply.
//
// Triggers (set by water_tanks.py): either sensor item changes, and at startup.
// Every run recomputes both tanks. The % and litres update on every reading, and a picture is
// redrawn as soon as its level (to two decimals) changes; an unchanged level leaves it alone.

const TANKS = [
  {
    title: 'Underground tank',
    shape: 'box',
    widthCm: 200, // 200 x 200 cm
    heightCm: 300, // 300 cm deep
    litresFull: 12000, // 200 * 200 * 300 cm3
    // 'height': the sensor reports the water height.
    // 'gap': the sensor reports the distance from itself (at the tank top) down to the water.
    readingIs: 'height',
    sensor: 'ESP32LaserSensorAndAntennaDistance',
    level: 'UndergroundTankLevel',
    water: 'UndergroundTankWater',
    picture: 'UndergroundTankPicture',
  },
  {
    title: 'Overhead tank',
    shape: 'cylinder',
    widthCm: 150, // diameter
    heightCm: 200,
    litresFull: 3534.29, // pi * 75^2 * 200 cm3
    readingIs: 'height',
    sensor: 'ESP32LaserSensorAndExtendedAntennaDistance',
    level: 'OverheadTankLevel',
    water: 'OverheadTankWater',
    picture: 'OverheadTankPicture',
  },
];


const BufferedImage = Java.type('java.awt.image.BufferedImage');
const Color = Java.type('java.awt.Color');
const BasicStroke = Java.type('java.awt.BasicStroke');
const RenderingHints = Java.type('java.awt.RenderingHints');
const Font = Java.type('java.awt.Font');
const GradientPaint = Java.type('java.awt.GradientPaint');
const LinearGradientPaint = Java.type('java.awt.LinearGradientPaint');
const Rect = Java.type('java.awt.geom.Rectangle2D$Double');
const RoundRect = Java.type('java.awt.geom.RoundRectangle2D$Double');
const Ellipse = Java.type('java.awt.geom.Ellipse2D$Double');
const Line = Java.type('java.awt.geom.Line2D$Double');
const Arc = Java.type('java.awt.geom.Arc2D$Double');
const Arc2D = Java.type('java.awt.geom.Arc2D'); // OPEN lives here, not on Arc2D.Double
// Java's float parameters refuse JS numbers that a float can't hold exactly (0.45, 157.33...):
// pass whole pixels, or Math.fround() for fractions.
const ImageIO = Java.type('javax.imageio.ImageIO');
const ByteArrayOutputStream = Java.type('java.io.ByteArrayOutputStream');
const Base64 = Java.type('java.util.Base64');

const W = 480;
const H = 360;

function rgb(hex, alpha) {
  const n = parseInt(hex.slice(1), 16);
  return new Color((n >> 16) & 255, (n >> 8) & 255, n & 255, alpha === undefined ? 255 : alpha);
}

const C = {
  panel: rgb('#F7F9FB'),
  panelEdge: rgb('#CFD8DC'),
  empty: rgb('#ECEFF1'),
  noReading: rgb('#CFD8DC'),
  wall: rgb('#90A4AE'),
  outline: rgb('#546E7A'),
  lid: rgb('#78909C'),
  grass: rgb('#7CB342'),
  soilTop: rgb('#BCAAA4'),
  soilBottom: rgb('#8D6E63'),
  waterLight: rgb('#64B5F6'),
  waterMid: rgb('#1E88E5'),
  waterDark: rgb('#1565C0'),
  surface: rgb('#BBDEFB'),
  text: rgb('#37474F'),
  textSoft: rgb('#607D8B'),
  white: rgb('#FFFFFF'),
};

function grouped(n) {
  return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

// Water height in cm, or null when there is no usable reading.
function waterHeightCm(tank) {
  const item = items.getItem(tank.sensor);
  if (item.isUninitialized) {
    return null;
  }
  const q = item.quantityState;
  const cm = q !== null && q !== undefined ? q.toUnit('cm').float : item.numericState;
  if (cm === null || cm === undefined || !isFinite(cm)) {
    return null;
  }
  return tank.readingIs === 'gap' ? tank.heightCm - cm : cm;
}

function setIfChanged(name, value) {
  const item = items.getItem(name);
  if (item.state !== value) {
    item.postUpdate(value);
  }
}

// Ticks at 25, 50 and 75 % on the inside of the right wall, labelled when fonts are available.
function drawTicks(g, right, top, height, fraction, withText) {
  g.setStroke(new BasicStroke(2));
  [0.25, 0.5, 0.75].forEach((t) => {
    const y = top + height * (1 - t);
    // White only when clearly under water; right at the light surface it would vanish.
    const under = fraction !== null && t <= fraction - 0.04;
    g.setColor(under ? C.white : C.outline);
    g.draw(new Line(right - 14, y, right - 2, y));
    if (withText) {
      g.setFont(new Font('SansSerif', Font.PLAIN, 11));
      g.drawString(Math.round(t * 100) + '%', Math.round(right - 44), Math.round(y + 4));
    }
  });
}

function drawBox(g, tank, fraction, withText) {
  const groundY = 70;
  // Soil and grass: this tank is underground.
  g.setPaint(new GradientPaint(0, groundY, C.soilTop, 0, H - 24, C.soilBottom));
  g.fill(new Rect(24, groundY, 240, H - 24 - groundY));
  g.setColor(C.grass);
  g.fill(new Rect(24, groundY - 6, 240, 6));

  // Inside of the tank, drawn to its real proportions.
  const ih = 236;
  const iw = ih * (tank.widthCm / tank.heightCm);
  const ix = 144 - iw / 2;
  const iy = groundY + 14;
  g.setColor(C.wall);
  g.fill(new Rect(ix - 8, iy - 8, iw + 16, ih + 16));
  g.setColor(fraction === null ? C.noReading : C.empty);
  g.fill(new Rect(ix, iy, iw, ih));
  // Manhole slab on the ground above the tank.
  g.setColor(C.lid);
  g.fill(new Rect(ix + iw / 2 - 22, groundY - 12, 44, 8));

  if (fraction !== null && fraction > 0) {
    const levelY = iy + ih * (1 - fraction);
    g.setPaint(new GradientPaint(0, Math.round(levelY), C.waterLight, 0, Math.round(iy + ih), C.waterDark));
    g.fill(new Rect(ix, levelY, iw, iy + ih - levelY));
    g.setColor(C.surface);
    g.setStroke(new BasicStroke(2));
    g.draw(new Line(ix, levelY, ix + iw, levelY));
  }
  drawTicks(g, ix + iw, iy, ih, fraction, withText);
}

function drawCylinder(g, tank, fraction, withText) {
  const ih = 216;
  const iw = ih * (tank.widthCm / tank.heightCm);
  const ix = 144 - iw / 2;
  const top = 44;
  const bottom = top + ih;
  const ry = 14;

  // Stand: two legs on a roof slab.
  g.setColor(C.wall);
  g.fill(new Rect(34, H - 34, 220, 10));
  g.setColor(C.lid);
  g.fill(new Rect(ix + 18, bottom + ry - 4, 8, H - 34 - (bottom + ry - 4)));
  g.fill(new Rect(ix + iw - 26, bottom + ry - 4, 8, H - 34 - (bottom + ry - 4)));

  // Inside of the tank.
  g.setColor(fraction === null ? C.noReading : C.empty);
  g.fill(new Ellipse(ix, bottom - ry, iw, 2 * ry));
  g.fill(new Rect(ix, top, iw, ih));

  if (fraction !== null && fraction > 0) {
    const levelY = top + ih * (1 - fraction);
    const fractions = Java.to([0, Math.fround(0.45), 1], 'float[]');
    const colors = Java.to([C.waterMid, C.waterLight, C.waterDark], 'java.awt.Color[]');
    g.setPaint(new LinearGradientPaint(Math.round(ix), 0, Math.round(ix + iw), 0, fractions, colors));
    g.fill(new Ellipse(ix, bottom - ry, iw, 2 * ry));
    g.fill(new Rect(ix, levelY, iw, bottom - levelY));
    g.setColor(C.surface);
    g.fill(new Ellipse(ix, levelY - ry, iw, 2 * ry));
  }

  // Outline: the sides, the front half of the bottom, the whole top rim and a lid.
  g.setColor(C.outline);
  g.setStroke(new BasicStroke(3));
  g.draw(new Line(ix, top, ix, bottom));
  g.draw(new Line(ix + iw, top, ix + iw, bottom));
  g.draw(new Arc(ix, bottom - ry, iw, 2 * ry, 180, 180, Arc2D.OPEN));
  g.draw(new Ellipse(ix, top - ry, iw, 2 * ry));
  g.setColor(C.lid);
  g.fill(new Ellipse(ix + iw / 2 - 20, top - 7, 40, 14));
  drawTicks(g, ix + iw, top, ih, fraction, withText);
}

// Largest font size (up to `size`) that fits `text` into `maxWidth` pixels.
function fitted(g, text, style, size, maxWidth) {
  let s = size;
  for (; s > 10; s -= 2) {
    g.setFont(new Font('SansSerif', style, s));
    if (g.getFontMetrics().stringWidth(text) <= maxWidth) {
      break;
    }
  }
  return g.getFont();
}

function drawText(g, tank, pct, litres, heightCm) {
  const x = 284;
  const maxWidth = W - x - 18;
  g.setColor(C.text);
  g.setFont(fitted(g, tank.title, Font.BOLD, 22, maxWidth));
  g.drawString(tank.title, x, 74);
  if (pct === null) {
    g.setColor(C.textSoft);
    g.setFont(fitted(g, 'No reading', Font.BOLD, 30, maxWidth));
    g.drawString('No reading', x, 140);
    return;
  }
  const big = pct.toFixed(2) + ' %';
  g.setColor(C.waterDark);
  g.setFont(fitted(g, big, Font.BOLD, 44, maxWidth));
  g.drawString(big, x, 140);
  const amount = grouped(litres) + ' l of ' + grouped(tank.litresFull) + ' l';
  g.setColor(C.text);
  g.setFont(fitted(g, amount, Font.PLAIN, 18, maxWidth));
  g.drawString(amount, x, 180);
  const water = 'Water ' + heightCm.toFixed(1) + ' of ' + tank.heightCm + ' cm';
  g.setColor(C.textSoft);
  g.setFont(fitted(g, water, Font.PLAIN, 14, maxWidth));
  g.drawString(water, x, 210);
}

// Returns the picture as a data URL (PNG). pct, litres and heightCm are null when there's no reading.
function drawPng(tank, pct, litres, heightCm) {
  const img = new BufferedImage(W, H, BufferedImage.TYPE_INT_ARGB);
  const g = img.createGraphics();
  try {
    g.setRenderingHint(RenderingHints.KEY_ANTIALIASING, RenderingHints.VALUE_ANTIALIAS_ON);
    g.setRenderingHint(RenderingHints.KEY_TEXT_ANTIALIASING, RenderingHints.VALUE_TEXT_ANTIALIAS_ON);
    g.setColor(C.panel);
    g.fill(new RoundRect(2, 2, W - 4, H - 4, 28, 28));
    g.setColor(C.panelEdge);
    g.setStroke(new BasicStroke(2));
    g.draw(new RoundRect(2, 2, W - 4, H - 4, 28, 28));

    let withText = true;
    try {
      g.setFont(new Font('SansSerif', Font.PLAIN, 12));
      g.getFontMetrics().stringWidth('0');
    } catch (e) {
      withText = false;
      console.warn('water-tanks: no fonts available, drawing shapes only: ' + e);
    }

    const fraction = pct === null ? null : pct / 100;
    if (tank.shape === 'box') {
      drawBox(g, tank, fraction, withText);
    } else {
      drawCylinder(g, tank, fraction, withText);
    }
    if (withText) {
      drawText(g, tank, pct, litres, heightCm);
    }
  } finally {
    g.dispose();
  }
  const out = new ByteArrayOutputStream();
  ImageIO.write(img, 'png', out);
  return 'data:image/png;base64,' + Base64.getEncoder().encodeToString(out.toByteArray());
}

// Redraw at once when the level (to two decimals) differs from the last picture drawn.
function drawIfChanged(tank, pct, litres, heightCm) {
  const key = 'drawn:' + tank.picture;
  const signature = pct === null ? 'none' : pct.toFixed(2);
  const hasPicture = !items.getItem(tank.picture).isUninitialized;
  if (hasPicture && cache.private.get(key) === signature) {
    return;
  }
  items.getItem(tank.picture).postUpdate(drawPng(tank, pct, litres, heightCm));
  cache.private.put(key, signature);
}

function update(tank) {
  const heightCm = waterHeightCm(tank);
  if (heightCm === null) {
    setIfChanged(tank.level, 'UNDEF');
    setIfChanged(tank.water, 'UNDEF');
    drawIfChanged(tank, null, null, null);
    return;
  }
  const pct = Math.round(Math.min(100, Math.max(0, (heightCm / tank.heightCm) * 100)) * 100) / 100;
  const litres = (pct / 100) * tank.litresFull;
  setIfChanged(tank.level, pct.toFixed(2));
  setIfChanged(tank.water, litres.toFixed(1) + ' l');
  drawIfChanged(tank, pct, litres, Math.min(tank.heightCm, Math.max(0, heightCm)));
}

TANKS.forEach((tank) => {
  try {
    update(tank);
  } catch (e) {
    console.error('water-tanks: ' + tank.title + ': ' + e);
  }
});
