// Light or dark, before the first paint: the device's choice in Instellingen (Systeem, Licht,
// Donker; stored on this device), else the phone's own setting. Also colours the status bar.
(() => {
  const KEY = "cmmn.theme";
  const BAR = { light: "#f6f7f9", dark: "#0e1116" };
  const media = matchMedia("(prefers-color-scheme: dark)");
  const read = () => {
    try {
      const value = localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : "system";
    } catch {
      return "system";
    }
  };
  let current = read();
  const choice = () => current;
  const apply = () => {
    const picked = choice();
    const theme = picked === "system" ? (media.matches ? "dark" : "light") : picked;
    const root = document.documentElement;
    root.dataset.theme = theme;
    root.dataset.themeChoice = picked;
    for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
      // One tag, no media query: it follows the theme in use, also when picked by hand.
      meta.removeAttribute("media");
      meta.content = BAR[theme];
    }
  };
  globalThis.commonplaceTheme = {
    choice,
    set(value) {
      current = value === "light" || value === "dark" ? value : "system";
      try {
        if (value === "light" || value === "dark") localStorage.setItem(KEY, value);
        else localStorage.removeItem(KEY);
      } catch {
        // No storage (private mode): the choice holds until the page closes.
      }
      apply();
    },
  };
  media.addEventListener("change", apply);
  apply();
})();
