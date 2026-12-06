import js from "@eslint/js";
import globals from "globals";

const FRONTEND_GLOBALS = {
  // Libraries
  lucide: "readonly",
  // Core UI & API helpers (ui.js, api-client.js, actions.js, sidebar.js)
  AUTH_NO_REFRESH: "writable",
  GeoAPI: "writable",
  boreliaFetch: "writable",
  boreliaAuthHeaders: "writable",
  GeoToast: "writable",
  GeoModal: "writable",
  GeoFocusTrap: "writable",
  GeoLoading: "writable",
  GeoActions: "writable",
  PxModal: "writable",
  escapeHtml: "writable",
  safeColor: "writable",
  safeJsonParse: "writable",
  arrayMinMax: "writable",
  arrayMin: "writable",
  arrayMax: "writable",
  downloadBlob: "writable",
  toggleSidebar: "writable",
  // App & Renderers / Views
  BoreliaApp: "writable",
  app: "writable",
  LogRenderer: "writable",
  CrossSectionRenderer: "writable",
  TieLineOverlay: "writable",
  MarkerSnapping: "writable",
  ShiftStretchControls: "writable",
  QualityScoreCard: "writable",
  MissingIntervalTable: "writable",
  EnvFlagBadges: "writable",
  SpikeVisualization: "writable",
  AdvancedQCPanel: "writable",
  ZoneReportPanel: "writable",
  UnitNormalizationPanel: "writable",
  TemplateWorkflowPanel: "writable",
  MultiWellView: "writable",
  SeismicTieView: "writable",
  CoreScalView: "writable",
  GeomechanicsView: "writable",
  ImageLogView: "writable",
  FormationTesterView: "writable",
  CollabManager: "writable",
};

export default [
  {
    ignores: ["node_modules/**", "frontend/js/vendor/**", "artifacts/**", ".tmp-ui/**", "borelia-test-*/**"],
  },
  {
    files: ["frontend/js/**/*.js"],
    ...js.configs.recommended,
    languageOptions: {
      ecmaVersion: 2024,
      sourceType: "script",
      globals: {
        ...globals.browser,
        ...FRONTEND_GLOBALS,
      },
    },
    rules: {
      ...js.configs.recommended.rules,
      "no-unused-vars": ["error", { vars: "local", args: "none", caughtErrors: "none", ignoreRestSiblings: true }],
      "no-redeclare": ["error", { builtinGlobals: false }],
      "no-empty": ["error", { allowEmptyCatch: true }],
    },
  },
  {
    files: ["scripts/**/*.js"],
    ...js.configs.recommended,
    languageOptions: {
      ecmaVersion: 2024,
      sourceType: "commonjs",
      globals: {
        ...globals.node,
        ...globals.browser,
        app: "readonly",
        GeoAPI: "readonly",
        GeoToast: "readonly",
        GeoModal: "readonly",
        escapeHtml: "readonly",
        arrayMinMax: "readonly",
      },
    },
    rules: {
      ...js.configs.recommended.rules,
      "no-unused-vars": ["error", { vars: "local", args: "none", caughtErrors: "none" }],
    },
  },
];
