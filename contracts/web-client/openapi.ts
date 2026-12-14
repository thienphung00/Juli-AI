// generated — do not edit.
// Regenerate: python scripts/contracts/generate.py (producer: scripts/contracts/producers/web_client.py)
// Source: the backend OpenAPI document (contracts/openapi.json), whitelisted operations.

export interface paths {
  "/v1/shops/me/sync-status": {
    get: operations["get_current_shop_sync_status_v1_shops_me_sync_status_get"];
  };
}

export interface components {
  schemas: {
    HTTPValidationError: {
      detail?: Array<components["schemas"]["ValidationError"]>;
    };
    SyncStatusResponse: {
      state: string;
      backfilling: boolean;
      history_days_done: number;
      history_days_total: number;
      data_through: string | null;
      late: boolean;
    };
    ValidationError: {
      loc: Array<string | number>;
      msg: string;
      type: string;
      input?: unknown;
      ctx?: Record<string, unknown>;
    };
  };
}

export interface operations {
  get_current_shop_sync_status_v1_shops_me_sync_status_get: {
    parameters: {
      header: {
        "x-shop-id": string;
      };
    };
    responses: {
      200: {
        content: {
          "application/json": components["schemas"]["SyncStatusResponse"];
        };
      };
      422: {
        content: {
          "application/json": components["schemas"]["HTTPValidationError"];
        };
      };
    };
  };
}
