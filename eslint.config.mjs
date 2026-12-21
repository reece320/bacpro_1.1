// ESLint for bacpro's own JavaScript.  tools/check_release.py runs it; any
// ESLint 9 will do (npm install --no-save eslint@9), nothing else is needed.
//
// The globals each part may use are listed here instead of coming from a
// package, so a new browser API or Node global is an error until someone
// adds it on purpose.
const readonly = (names) => Object.fromEntries(names.map((name) => [name, "readonly"]));

const BROWSER = [
  "Blob", "CSS", "MutationObserver", "ResizeObserver", "URL", "URLSearchParams",
  "clearInterval", "clearTimeout", "document", "fetch", "getComputedStyle", "history",
  "localStorage", "location", "requestAnimationFrame", "setInterval", "setTimeout", "window",
];
// Browser test scripts and tools run in Node; the callbacks they hand to
// page.evaluate run in the page, so they may name browser globals too.
const NODE = ["console", "process", "require", "module", "setTimeout"];
const PAGE = ["Event", "PerformanceObserver", "document", "fetch", "getComputedStyle",
  "requestAnimationFrame", "window"];

const RULES = {
  "no-undef": "error",
  "no-unused-vars": "error",
  "no-redeclare": "error",
  "no-dupe-keys": "error",
  "no-unreachable": "error",
};

export default [
  {
    files: ["static/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      // csv.js exports for the Node tests when module exists.
      globals: { ...readonly(BROWSER), module: "readonly" },
    },
    rules: RULES,
  },
  {
    files: ["tests/**/*.js", "tools/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: readonly([...new Set([...NODE, ...PAGE])]),
    },
    rules: RULES,
  },
];
