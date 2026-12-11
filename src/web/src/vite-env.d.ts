/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** 后端 API 地址，来自 .env 的 VITE_API_BASE_URL */
  readonly VITE_API_BASE_URL: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
