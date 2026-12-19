import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: { sans: ['"Inter Variable"', "Inter", "system-ui", "sans-serif"] },
      colors: {
        brand: {
          50: "#eff4ff",
          100: "#d1e0ff",
          200: "#b2ccff",
          400: "#528bff",
          500: "#155eff",
          600: "#004eeb",
          700: "#0040c1",
        },
        accent: "#007aff",
        surface: "#f9fafb",
        ink: {
          900: "#0b1220",
          700: "#344054",
          500: "#667085",
          300: "#d0d5dd",
          200: "#eaecf0",
          100: "#f2f4f7",
        },
        ok: { 50: "#ecfdf3", 600: "#067647" },
        warn: { 50: "#fffaeb", 600: "#b54708" },
        bad: { 50: "#fef3f2", 600: "#b42318" },
      },
      boxShadow: {
        card: "0 1px 2px rgba(16,24,40,0.04), 0 1px 3px rgba(16,24,40,0.06)",
        lift: "0 8px 24px -8px rgba(0,78,235,0.18), 0 2px 6px rgba(16,24,40,0.06)",
      },
      keyframes: {
        drift: {
          "0%,100%": { transform: "translate3d(0,0,0)" },
          "50%": { transform: "translate3d(2%,3%,0)" },
        },
        rise: { from: { opacity: "0", transform: "translateY(6px)" }, to: { opacity: "1", transform: "none" } },
      },
      animation: { drift: "drift 40s ease-in-out infinite", rise: "rise 240ms ease-out both" },
    },
  },
  plugins: [],
};

export default config;
