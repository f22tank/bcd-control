import { useEffect, useState } from "react";

export type Theme = "dark" | "light";

function preferred(): Theme {
  const saved = localStorage.getItem("bcdc.theme");
  if (saved === "dark" || saved === "light") return saved;
  return window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
}

export function initTheme(): void {
  document.documentElement.dataset.theme = preferred();
}

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(preferred);
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    localStorage.setItem("bcdc.theme", next);
    setTheme(next);
  };
  return [theme, toggle];
}

