import React from "react";
import ReactDOM from "react-dom/client";
import { registerSW } from "virtual:pwa-register";
import App from "./App";
import { AppStateProvider } from "@/state/AppStateContext";
import { ErrorProvider } from "@/state/ErrorContext";
import { FeedbackProvider } from "@/state/FeedbackContext";
import { QueryProvider } from "@/state/QueryProvider";
import "./index.css";

// Precaches the app shell so the SPA itself can boot with zero network requests
// succeeding -- offline data support is useless if the app can't even load. autoUpdate (with
// skipWaiting/clientsClaim in vite.config.ts) means a newer build takes over as soon as it has
// downloaded and reloads the page once, rather than prompting; fine for a single-user app.
registerSW({ immediate: true });

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorProvider>
      <QueryProvider>
        <FeedbackProvider>
          <AppStateProvider>
            <App />
          </AppStateProvider>
        </FeedbackProvider>
      </QueryProvider>
    </ErrorProvider>
  </React.StrictMode>,
);
