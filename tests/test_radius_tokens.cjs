"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const CSS_PATH = path.resolve(__dirname, "..", "pages", "直播面板", "app.css");
const EXPECTED_TOKENS = {
  "--r-micro": "6px",
  "--r-control": "8px",
  "--r-subcard": "12px",
  "--r-panel": "16px",
  "--r-stage": "20px",
  "--r-pill": "999px",
  "--radius": "var(--r-panel)",
};
const ALLOWED_RADIUS_ATOMS = new Set([
  "var(--r-micro)",
  "var(--r-control)",
  "var(--r-subcard)",
  "var(--r-panel)",
  "var(--r-stage)",
  "var(--r-pill)",
  "50%",
  "0",
  "inherit",
]);

function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

function parseTopAndNestedRules(css) {
  const rules = [];
  let i = 0;
  const n = css.length;

  function readBlock(prefix) {
    while (i < n) {
      while (i < n && /\s/.test(css[i])) i += 1;
      if (i >= n || css[i] === "}") {
        i += 1;
        return;
      }
      const start = i;
      while (i < n && css[i] !== "{" && css[i] !== "}") i += 1;
      if (i >= n || css[i] === "}") {
        i += 1;
        return;
      }
      const header = css.slice(start, i).trim().replace(/\s+/g, " ");
      i += 1; // consume '{'
      if (header.startsWith("@media") || header.startsWith("@supports")) {
        readBlock(header);
      } else if (header.startsWith("@keyframes")) {
        let depth = 1;
        while (i < n && depth > 0) {
          if (css[i] === "{") depth += 1;
          else if (css[i] === "}") depth -= 1;
          i += 1;
        }
      } else {
        const bodyStart = i;
        while (i < n && css[i] !== "}") i += 1;
        const body = css.slice(bodyStart, i);
        i += 1; // consume '}'
        const declarations = [];
        for (const rawDecl of body.split(";")) {
          const trimmed = rawDecl.trim();
          if (!trimmed) continue;
          const colon = trimmed.indexOf(":");
          if (colon === -1) continue;
          declarations.push({
            prop: trimmed.slice(0, colon).trim().toLowerCase(),
            value: trimmed.slice(colon + 1).trim().replace(/\s+/g, " "),
          });
        }
        rules.push({ media: prefix, selector: header, declarations });
      }
    }
  }

  readBlock("");
  return rules;
}

function getRuleRadius(rules, exactSelector) {
  const matched = rules.filter(
    (r) => !r.media && r.selector.split(",").map((s) => s.trim()).includes(exactSelector)
  );
  for (const rule of matched) {
    const decl = rule.declarations.find((d) => d.prop === "border-radius");
    if (decl) return decl.value;
  }
  return null;
}

function run() {
  const raw = fs.readFileSync(CSS_PATH, "utf8");
  const clean = stripComments(raw);

  // 1. Balanced braces
  let balance = 0;
  for (const ch of clean) {
    if (ch === "{") balance += 1;
    else if (ch === "}") balance -= 1;
    assert.ok(balance >= 0, "Unexpected closing brace in app.css");
  }
  assert.equal(balance, 0, "Unbalanced braces in app.css");

  const rules = parseTopAndNestedRules(clean);
  assert.ok(rules.length > 50, "Expected parsed CSS rules from live panel app.css");

  // 2. Canonical :root token scale
  const rootRules = rules.filter((r) => !r.media && r.selector === ":root");
  assert.ok(rootRules.length >= 1, "Missing :root block");
  const rootMap = new Map();
  for (const r of rootRules) {
    for (const d of r.declarations) rootMap.set(d.prop, d.value);
  }
  for (const [token, expected] of Object.entries(EXPECTED_TOKENS)) {
    assert.equal(rootMap.get(token), expected, `Token ${token} must equal ${expected}`);
  }

  // 3. Every border-radius declaration strictly uses semantic tokens / 50% / 0 / inherit
  let radiusCount = 0;
  for (const rule of rules) {
    for (const decl of rule.declarations) {
      if (decl.prop === "border-radius" || /^border-(top|bottom)-(left|right)-radius$/.test(decl.prop)) {
        radiusCount += 1;
        const atoms = decl.value.replace(/\s*\/\s*/g, " ").split(/\s+/).filter(Boolean);
        for (const atom of atoms) {
          assert.ok(
            ALLOWED_RADIUS_ATOMS.has(atom),
            `Disallowed border-radius atom "${atom}" in "${rule.selector}" (${decl.prop}: ${decl.value})`
          );
        }
      }
    }
  }
  assert.ok(radiusCount >= 30, `Expected >= 30 border-radius declarations, got ${radiusCount}`);

  // 4. Zero clipped accent borders on rounded boxes
  for (const rule of rules) {
    const hasRadius = rule.declarations.some(
      (d) => d.prop === "border-radius" && d.value !== "0"
    );
    if (!hasRadius) continue;

    for (const decl of rule.declarations) {
      if (/^border-(left|right|top|bottom)$/.test(decl.prop)) {
        const pxMatch = decl.value.match(/\b(\d+(?:\.\d+)?)px\b/);
        if (pxMatch) {
          assert.ok(
            Number(pxMatch[1]) < 2,
            `Rounded rule "${rule.selector}" must not use thick ${decl.prop}: ${decl.value}`
          );
        }
      }
      if (decl.prop === "box-shadow") {
        assert.ok(
          !/inset\s+[2-9]\d*px\s+0\b/.test(decl.value),
          `Rounded rule "${rule.selector}" must not use clipped inset bar shadow: ${decl.value}`
        );
      }
    }
  }

  // 5. Floating ::before capsule accent bars present on callouts and mapping rules
  for (const sel of [
    ".mapping-rule::before",
    ".emotion-readout::before",
    ".soullink-vts-notice::before",
    ".mapping-validation-item::before",
  ]) {
    assert.equal(
      getRuleRadius(rules, sel),
      "var(--r-pill)",
      `Expected ${sel} to declare border-radius: var(--r-pill)`
    );
  }

  // 6. Concentric hierarchy spot checks
  assert.equal(getRuleRadius(rules, ".layout"), "var(--r-stage)");
  assert.equal(getRuleRadius(rules, ".topbar"), "var(--r-panel)");
  assert.equal(getRuleRadius(rules, ".soullink-monitor"), "var(--r-panel)");
  assert.equal(getRuleRadius(rules, ".subtitle-preview-panel"), "var(--r-panel)");
  assert.equal(getRuleRadius(rules, ".character-stage"), "var(--r-subcard)");
  assert.equal(getRuleRadius(rules, ".subtitle-stage"), "var(--r-subcard)");
  assert.equal(getRuleRadius(rules, ".mapping-rule"), "var(--r-subcard)");
  assert.equal(getRuleRadius(rules, ".live2d-zoom-controls"), "var(--r-subcard)");
  assert.equal(getRuleRadius(rules, "button"), "var(--r-control)");
  assert.equal(getRuleRadius(rules, ".mapping-anchor-group"), "var(--r-control)");
  assert.equal(getRuleRadius(rules, ".live2d-zoom-controls button"), "var(--r-micro)");
  assert.equal(getRuleRadius(rules, ".parameter-chip"), "var(--r-micro)");

  console.log(`PASS live_stream_companion radius audit (${radiusCount} border-radius declarations, 0 bare px)`);
}

run();
