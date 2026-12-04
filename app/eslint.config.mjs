import eslint from "@eslint/js";
import hooks from "eslint-plugin-react-hooks";
import globals from "globals";
import tseslint from "typescript-eslint";

export default tseslint.config(
  {
    ignores: [
      "dist/**",
      "src-tauri/**",
      "test-results/**",
      "playwright-report/**",
      "src/api/schema.d.ts",
      "src/api/events.d.ts",
      "src/api/events-validator.js",
      "src/api/settings-schema.ts",
    ],
  },
  eslint.configs.recommended,
  { files: ["**/*.mjs"], languageOptions: { globals: globals.node } },
  {
    files: ["**/*.{ts,tsx}"],
    extends: tseslint.configs.strict,
    languageOptions: { globals: { ...globals.browser, ...globals.node } },
    plugins: { "react-hooks": hooks },
    rules: hooks.configs.recommended.rules,
  },
);
