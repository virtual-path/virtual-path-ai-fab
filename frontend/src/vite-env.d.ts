/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Optional API base (empty = same origin, e.g. "/api" via Vite proxy or nginx). */
  readonly VITE_API_BASE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
