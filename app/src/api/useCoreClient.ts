import { useMemo } from "react";
import { coreToken } from "../stores/connection";
import { createCoreClient } from "./client";

/** A REST client that always sends the connection's current token. */
export function useCoreClient() {
  return useMemo(() => createCoreClient(coreToken), []);
}
