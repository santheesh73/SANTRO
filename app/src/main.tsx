import "@fontsource-variable/inter";
import "@fontsource-variable/space-grotesk";
import "@fontsource/jetbrains-mono/400.css";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { HashRouter } from "react-router";
import App from "./App";
import { MiniApp } from "./desktop/MiniApp";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("Missing Santro app root.");

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={new QueryClient()}>
      {window.location.hash.startsWith("#/mini") ? (
        <MiniApp />
      ) : (
        <HashRouter>
          <App />
        </HashRouter>
      )}
    </QueryClientProvider>
  </StrictMode>,
);
