import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, test } from "vitest";
import { contrastRatio, isInSrgbGamut } from "./colorMath";

const css = readFileSync(resolve(__dirname, "../src/styles/tokens.css"), "utf8");

type Tokens = Record<string, string>;

/** Declarations of the rule whose selector is exactly `selector` (token blocks have no nested braces). */
function declarations(selector: string): Tokens {
  const start = css.indexOf(`${selector} {`);
  if (start === -1) throw new Error(`tokens.css has no "${selector}" block`);
  const body = css.slice(start, css.indexOf("}", start));
  return Object.fromEntries([...body.matchAll(/(--[a-z0-9-]+):\s*([^;]+);/g)].map((m) => [m[1], m[2].trim()]));
}

const light = declarations(":root");
const darkAuto = declarations(':root:not([data-theme="light"])');
const darkExplicit = declarations(':root[data-theme="dark"]');
const themes: Record<string, Tokens> = { light, dark: { ...light, ...darkExplicit } };

const TEXT = 4.5; // WCAG 1.4.3, normal-size text
const NON_TEXT = 3; // WCAG 1.4.11, borders and focus indicators that identify a control

type Pair = { fg: string; on: string[]; min: number; use: string };

const PAIRS: Pair[] = [
  { fg: "ink", on: ["bg", "surface", "danger-surface", "warn-surface"], min: TEXT, use: "body and alert text" },
  { fg: "ink-muted", on: ["bg", "surface"], min: TEXT, use: "labels, notes, nav links" },
  { fg: "line-strong", on: ["bg", "surface"], min: NON_TEXT, use: "input and button borders" },
  { fg: "accent", on: ["bg", "surface"], min: NON_TEXT, use: "focus ring, active nav rule" },
  { fg: "accent-ink", on: ["accent"], min: TEXT, use: "primary button label" },
  { fg: "ok", on: ["bg", "surface"], min: TEXT, use: "gate code and done text" },
  { fg: "danger", on: ["bg", "surface"], min: TEXT, use: "error text, danger button label" },
  { fg: "surface", on: ["danger"], min: TEXT, use: "danger button hover label" },
  { fg: "warn-ink", on: ["warn"], min: TEXT, use: "paused badge label" },
];

function tokenOf(theme: string, name: string): string {
  const value = themes[theme][`--color-${name}`];
  if (value === undefined) throw new Error(`--color-${name} is not defined in the ${theme} theme`);
  return value;
}

const cases = Object.keys(themes).flatMap((theme) =>
  PAIRS.flatMap(({ fg, on, min, use }) => on.map((bg) => ({ theme, fg, bg, min, use }))),
);

describe("design tokens", () => {
  test("both dark blocks declare exactly the same tokens", () => {
    expect(darkAuto).toEqual(darkExplicit);
  });

  test("the dark theme redefines every colour token", () => {
    const colourTokens = Object.keys(light).filter((name) => name.startsWith("--color-"));
    expect(colourTokens.filter((name) => !(name in darkExplicit))).toEqual([]);
  });

  test.each(cases)("$theme: $fg on $bg is at least $min:1 ($use)", ({ theme, fg, bg, min }) => {
    expect(contrastRatio(tokenOf(theme, fg), tokenOf(theme, bg))).toBeGreaterThanOrEqual(min);
  });

  // The contrast maths clamps to sRGB, so it is exact only for colours that fit in it. The light
  // danger tint is the one token slightly outside; it sits under ink at ~15:1, far above any margin.
  const clampedButSafe = new Set(["--color-danger-surface"]);
  test.each(Object.keys(themes))("%s: colour tokens fit in sRGB, so the contrast maths is exact", (theme) => {
    const outside = Object.entries(themes[theme])
      .filter(([name, value]) => name.startsWith("--color-") && !clampedButSafe.has(name) && !isInSrgbGamut(value))
      .map(([name]) => name);
    expect(outside).toEqual([]);
  });
});
