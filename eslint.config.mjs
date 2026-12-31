// Configuração ESLint (flat config) para o JavaScript da AstroTools.
// Foca-se em erros reais (identificadores não declarados, chaves duplicadas,
// código inalcançável) sem impor estilo — o projeto usa vanilla JS + Pico.css.
import globals from "globals";

export default [
  // Bundle de terceiros (Chart.js UMD) não é lintado.
  { ignores: ["app/static/js/vendor/**"] },
  {
    files: ["app/static/js/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: {
        ...globals.browser,
        // Símbolos definidos noutros ficheiros carregados por base.html / templates
        TRANSLATIONS: "readonly",
        SUPPORTED_LANGUAGES: "readonly",
        getLanguage: "readonly",
        setLanguage: "readonly",
        t: "readonly",
        applyTranslations: "readonly",
        translateKey: "readonly",
        Chart: "readonly",
      },
    },
    rules: {
      "no-undef": "error",
      "no-dupe-keys": "error",
      "no-unreachable": "error",
    },
  },
];
