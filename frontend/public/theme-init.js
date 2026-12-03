// Sets the colour theme before the first paint, so a dark page does not flash
// light. The same rules are in src/lib/theme.ts, which keeps the theme current
// afterwards; keep the two in step. An external file rather than an inline
// script, so a Content-Security-Policy without 'unsafe-inline' allows it.
(function () {
  var choice = "system";
  try {
    choice = localStorage.getItem("citeguard.theme") || "system";
  } catch (e) {}
  var dark =
    choice === "dark" ||
    (choice !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.style.colorScheme = dark ? "dark" : "light";
})();
