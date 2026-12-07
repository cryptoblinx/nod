/** OKLCH to sRGB and WCAG 2.x contrast, so token contrast is computed rather than estimated. */

type Rgb = readonly [number, number, number];
type Oklch = { l: number; c: number; h: number };

const GAMUT_TOLERANCE = 1e-4;

export function parseOklch(value: string): Oklch {
  const match = /^oklch\(\s*([\d.]+)%\s+([\d.]+)\s+([\d.]+)\s*\)$/.exec(value.trim());
  if (!match) throw new Error(`Not an oklch(L% C H) colour: ${value}`);
  return { l: Number(match[1]) / 100, c: Number(match[2]), h: Number(match[3]) };
}

/** Linear-light sRGB (Ottosson's inverse OKLab matrices). Components outside 0..1 are out of gamut. */
function oklchToLinearSrgb({ l, c, h }: Oklch): Rgb {
  const radians = (h * Math.PI) / 180;
  const a = c * Math.cos(radians);
  const b = c * Math.sin(radians);
  const lms = [l + 0.3963377774 * a + 0.2158037573 * b, l - 0.1055613458 * a - 0.0638541728 * b, l - 0.0894841775 * a - 1.291485548 * b].map(
    (v) => v ** 3,
  );
  const [L, M, S] = lms;
  return [
    4.0767416621 * L - 3.3077115913 * M + 0.2309699292 * S,
    -1.2684380046 * L + 2.6097574011 * M - 0.3413193965 * S,
    -0.0041960863 * L - 0.7034186147 * M + 1.707614701 * S,
  ];
}

export function isInSrgbGamut(value: string): boolean {
  return oklchToLinearSrgb(parseOklch(value)).every((v) => v >= -GAMUT_TOLERANCE && v <= 1 + GAMUT_TOLERANCE);
}

const clamp01 = (v: number) => Math.min(1, Math.max(0, v));
const encode = (v: number) => (v <= 0.0031308 ? 12.92 * v : 1.055 * v ** (1 / 2.4) - 0.055);
const decode = (v: number) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);

/** The colour as a display shows it: clamped to sRGB and rounded to 8 bits per channel. */
function displayLinear(value: string): Rgb {
  const [r, g, b] = oklchToLinearSrgb(parseOklch(value)).map((v) => decode(Math.round(encode(clamp01(v)) * 255) / 255));
  return [r, g, b];
}

function relativeLuminance(value: string): number {
  const [r, g, b] = displayLinear(value);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrastRatio(foreground: string, background: string): number {
  const [hi, lo] = [relativeLuminance(foreground), relativeLuminance(background)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}
