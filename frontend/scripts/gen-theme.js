// Generates app/theme.css: every palette shade as an RGB CSS variable, with a
// dark-mode remap (light tints ↔ deep tints), so classes like
// bg-lavender-300 / text-coral-600 work in both themes without `dark:` variants.
//
// Brand colours (OpsSteward colour scheme):
//   Lavender Steel  #8E93CB  — brand primary
//   Coral Rush      #F8769C  — brand accent and actions
//   Blossom Vapor   #FFDBED  — paper and soft backgrounds
//
// Token tiers (per modern-web-guidance "CSS: Modern Architecture"):
//   Tier 1 — literal shades: --c-<family>-<shade>  (generated below)
//   Tier 2 — semantic tokens: --s-<name>          (derived from Tier 1 below)
// Run: node scripts/gen-theme.js
const fs = require("fs");
const colors = require("tailwindcss/colors");

const SHADES = ["50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950"];
// Mirror the light end onto the dark end; keep 500/600 (solid buttons, accents).
const DARK = { 50: "950", 100: "900", 200: "800", 300: "700", 400: "600", 500: "500", 600: "600", 700: "300", 800: "200", 900: "100", 950: "50" };
// Neutral muted text (400/500) must stay readable on a dark page: lift it.
const NEUTRAL_TEXT = { 400: "500", 500: "400", 600: "400" };
const rgb = (hex) => { const n = parseInt(hex.startsWith("#") ? hex.slice(1) : hex, 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; };
const mix = (a, b, t) => a.map((v, i) => Math.round(v * (1 - t) + b[i] * t));
const PAGE_DARK = rgb("#0f0d0b");
const fmt = (c) => c.join(" ");
const shadeIndex = (s) => SHADES.indexOf(s);

// Monochromatic scale from a base hex: pale tints (50) → base (500) → deep shades (950).
const shadeScale = (hex) => {
  const base = rgb(hex);
  return SHADES.map((_, i) => {
    const f = i / (SHADES.length - 1);
    let c;
    if (f <= 0.5) {
      const amt = 0.05 + f * 1.9; // 0.05 .. 1.0
      c = mix(base, [255, 255, 255], 1 - amt);
    } else {
      const amt = 1.0 - (f - 0.5) * 1.8; // 1.0 .. 0.1
      c = mix(base, [0, 0, 0], 1 - amt);
    }
    return c;
  });
};

const FAMILIES = {
  stone: colors.stone,
  gray: colors.stone,
  emerald: colors.emerald,
  amber: colors.amber,
  sky: colors.sky,
  lavender: shadeScale("#8E93CB"), // Lavender Steel
  coral: shadeScale("#F8769C"),     // Coral Rush
  blossom: shadeScale("#FFDBED"),   // Blossom Vapor
};

// Normalise every family to an array of RGB swatches indexed by SHADES.
const swatches = Object.fromEntries(
  Object.entries(FAMILIES).map(([fam, pal]) => [
    fam,
    SHADES.map((s) => {
      const v = pal[s];
      return v ? rgb(v) : pal[shadeIndex(s)];
    }),
  ])
);

const neutral = (fam) => fam === "stone" || fam === "gray";

let light = [], dark = [];
for (const [fam, c] of Object.entries(swatches)) {
  for (let i = 0; i < SHADES.length; i++) {
    const s = SHADES[i];
    light.push(`  --c-${fam}-${s}: ${fmt(c[i])};`);
    const shade = neutral(fam) && NEUTRAL_TEXT[s] ? NEUTRAL_TEXT[s] : DARK[s];
    let d = c[shadeIndex(shade)];
    if (!neutral(fam) && (s === "50" || s === "100")) d = mix(d, PAGE_DARK, s === "50" ? 0.68 : 0.5);
    if (neutral(fam) && s === "50") d = rgb("#1a1715");
    if (neutral(fam) && s === "100") d = rgb("#24201d");
    dark.push(`  --c-${fam}-${s}: ${fmt(d)};`);
  }
}

// Tier 2 semantic design tokens, derived from Tier 1 literal shades via var()
// references so they track light/dark remaps automatically.
const semanticLight = [
  "  --s-accent: rgb(var(--c-coral-600));",
  "  --s-accent-hover: rgb(var(--c-coral-700));",
  "  --s-accent-subtle-bg: rgb(var(--c-coral-100));",
  "  --s-accent-subtle-text: rgb(var(--c-coral-900));",
  "  --s-surface: rgb(var(--paper));",
  "  --s-surface-raised: rgb(var(--c-white));",
  "  --s-border: rgb(var(--c-stone-200));",
  "  --s-border-soft: rgb(var(--c-stone-200) / 0.6);",
  "  --s-text-primary: rgb(var(--ink));",
  "  --s-text-secondary: rgb(var(--c-stone-500));",
  "  --s-text-muted: rgb(var(--c-stone-400));",
  "  --s-focus-ring: rgb(var(--c-coral-500));",
];
const semanticDark = [
  "  --s-accent: rgb(var(--c-coral-600));",
  "  --s-accent-hover: rgb(var(--c-coral-700));",
  "  --s-accent-subtle-bg: rgb(var(--c-coral-100));",
  "  --s-accent-subtle-text: rgb(var(--c-coral-900));",
  "  --s-surface: rgb(var(--paper));",
  "  --s-surface-raised: rgb(var(--c-white) / 0.72);",
  "  --s-border: rgb(var(--c-white) / 0.5);",
  "  --s-border-soft: rgb(var(--c-white) / 0.35);",
  "  --s-text-primary: rgb(var(--ink));",
  "  --s-text-secondary: rgb(var(--c-stone-400));",
  "  --s-text-muted: rgb(var(--c-stone-500));",
  "  --s-focus-ring: rgb(var(--c-coral-500));",
];

const extraLight = [
  "  --c-white: 255 255 255;",
  "  --paper: 254 239 247;",
  "  --ink: 14 14 20;",
  "  --chip-text: 14 14 20;",
  ...semanticLight,
  "  color-scheme: light;",
];
const extraDark = [
  "  --c-white: 28 25 23;",
  "  --paper: 15 13 11;",
  "  --ink: 245 243 239;",
  "  --chip-text: 245 243 239;",
  ...semanticDark,
  "  color-scheme: dark;",
];

const css = `/* Generated by scripts/gen-theme.js — do not edit by hand. */
:root {\n${light.concat(extraLight).join("\n")}
}\n:root[data-theme="dark"] {\n${dark.concat(extraDark).join("\n")}
}\n@media (prefers-color-scheme: dark) {\n  :root:not([data-theme="light"]) {\n${dark.concat(extraDark).map((l) => "  " + l).join("\n")}
  }\n}\n`;
fs.writeFileSync(__dirname + "/../app/theme.css", css);
console.log("wrote app/theme.css");
