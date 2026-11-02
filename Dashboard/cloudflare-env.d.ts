declare namespace Cloudflare {
  interface Env {
    AHSAN_CHATGPT_PILOT_ENABLED?: string;
    DB?: D1Database;
    BUCKET?: R2Bucket;
    AHSAN_CORE_URL?: string;
    AHSAN_CORE_SERVICE_SECRET?: string;
    AHSAN_OWNER_EMAIL?: string;
    AHSAN_SITE_ORIGIN?: string;
  }
}
