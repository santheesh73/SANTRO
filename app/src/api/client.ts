import createClient from "openapi-fetch";
import type { components, paths } from "./schema";
import { contractVersion } from "./version";

export type Health = components["schemas"]["Health"];
export const coreOrigin = normalizeCoreOrigin(
  import.meta.env.VITE_SANTRO_CORE_ORIGIN ?? "http://127.0.0.1:7777",
);

function normalizeCoreOrigin(value: string) {
  const url = new URL(value);
  if (
    url.protocol !== "http:" ||
    url.hostname !== "127.0.0.1" ||
    url.username ||
    url.password ||
    url.pathname !== "/" ||
    url.search ||
    url.hash
  ) {
    throw new Error("Santro Core must use an HTTP origin on 127.0.0.1.");
  }
  return url.origin;
}

export class ContractMismatch extends Error {
  constructor(readonly received: string) {
    super(`Core contract ${received} is incompatible with app contract ${contractVersion}.`);
  }
}

export class CoreApiError extends Error {
  constructor(
    readonly code: components["schemas"]["ApiError"]["code"],
    message: string,
    readonly details?: unknown,
  ) {
    super(message);
  }
}

export function checkContract(value: string) {
  if (!/^\d+\.\d+\.\d+(?:[-+][\w.+-]+)?$/.test(value)) {
    throw new Error("Santro Core sent an invalid contract version.");
  }
  if (value.split(".")[0] !== contractVersion.split(".")[0]) {
    throw new ContractMismatch(value);
  }
}

export function createCoreClient(getToken: () => string | null, origin = coreOrigin) {
  const client = createClient<paths>({ baseUrl: normalizeCoreOrigin(origin) });
  client.use({
    onRequest({ request, schemaPath }) {
      request.headers.set("Accept", "application/json");
      const token = getToken();
      if (token && schemaPath !== "/api/v1/health") {
        request.headers.set("Authorization", `Bearer ${token}`);
      }
      return request;
    },
    onResponse({ response }) {
      const version = response.headers.get("X-Santro-Contract");
      if (!version) {
        throw new Error("Santro Core did not send an X-Santro-Contract header.");
      }
      checkContract(version);
      return response;
    },
  });
  return client;
}

export async function getHealth(client: ReturnType<typeof createCoreClient>, signal: AbortSignal) {
  const { data, error } = await client.GET("/api/v1/health", {
    signal: AbortSignal.any([signal, AbortSignal.timeout(2500)]),
  });
  if (error) {
    throw new CoreApiError(error.error.code, error.error.message, error.error.details);
  }
  checkContract(data.contract_version);
  return data;
}

export function eventsUrl(origin: string, token: string) {
  const url = new URL("/api/v1/events", normalizeCoreOrigin(origin));
  url.protocol = "ws:";
  url.searchParams.set("token", token);
  return url.href;
}
