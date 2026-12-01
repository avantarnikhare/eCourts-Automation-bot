import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./src/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        ink: "#142238",
        paper: "#f4f6fa",
        navy: "#102a43",
      },
    },
  },
  plugins: [],
};

export default config;
