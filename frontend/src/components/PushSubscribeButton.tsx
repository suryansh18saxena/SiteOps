"use client";

// Standalone "enable push alerts" button for the alerts feature.
//
// Wiring (follow-up, owned by the page that renders it): drop
// <PushSubscribeButton /> into a page, and serve a service worker at
// `serviceWorkerPath` (default "/sw.js") that shows the notification. The
// backend sends a JSON payload `{ "title": string, "body": string }`:
//
//   self.addEventListener("push", (event) => {
//     const { title, body } = event.data.json();
//     event.waitUntil(self.registration.showNotification(title, { body }));
//   });

import { useCallback, useEffect, useState } from "react";

import { apiJson } from "@/lib/api";

type Status = "checking" | "unsupported" | "idle" | "working" | "subscribed" | "denied";

interface Props {
  /** URL of the service worker that handles `push` events. */
  serviceWorkerPath?: string;
  /** VAPID public key (base64url). Fetched from the backend when omitted. */
  vapidPublicKey?: string;
  className?: string;
}

function urlBase64ToBytes(base64Url: string): Uint8Array<ArrayBuffer> {
  const padded = base64Url + "=".repeat((4 - (base64Url.length % 4)) % 4);
  const raw = atob(padded.replace(/-/g, "+").replace(/_/g, "/"));
  const bytes = new Uint8Array(new ArrayBuffer(raw.length));
  for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
  return bytes;
}

function pushSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    "serviceWorker" in navigator &&
    "PushManager" in window &&
    "Notification" in window
  );
}

export default function PushSubscribeButton({
  serviceWorkerPath = "/sw.js",
  vapidPublicKey,
  className,
}: Props) {
  const [status, setStatus] = useState<Status>("checking");
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      if (!pushSupported()) return "unsupported" as const;
      if (Notification.permission === "denied") return "denied" as const;
      const registration = await navigator.serviceWorker.getRegistration(serviceWorkerPath);
      const existing = await registration?.pushManager.getSubscription();
      return existing ? ("subscribed" as const) : ("idle" as const);
    })()
      .catch(() => "idle" as const)
      .then((next) => {
        if (!cancelled) setStatus(next);
      });
    return () => {
      cancelled = true;
    };
  }, [serviceWorkerPath]);

  const subscribe = useCallback(async () => {
    setStatus("working");
    setMessage(null);
    try {
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        setStatus(permission === "denied" ? "denied" : "idle");
        return;
      }

      const publicKey =
        vapidPublicKey ??
        (await apiJson<{ public_key: string }>("/api/alerts/vapid-public-key/")).public_key;
      if (!publicKey) {
        throw new Error("Push alerts are not configured on the server yet.");
      }

      await navigator.serviceWorker.register(serviceWorkerPath);
      const registration = await navigator.serviceWorker.ready;
      const subscription =
        (await registration.pushManager.getSubscription()) ??
        (await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: urlBase64ToBytes(publicKey),
        }));

      await apiJson("/api/alerts/subscribe/", {
        method: "POST",
        body: JSON.stringify(subscription.toJSON()),
      });
      setStatus("subscribed");
    } catch (err) {
      setStatus("idle");
      setMessage(err instanceof Error ? err.message : "Could not enable push alerts.");
    }
  }, [serviceWorkerPath, vapidPublicKey]);

  const sendTest = useCallback(async () => {
    setMessage(null);
    try {
      await apiJson("/api/alerts/test/", { method: "POST" });
      setMessage("Test notification sent.");
    } catch (err) {
      setMessage(err instanceof Error ? err.message : "Could not send a test notification.");
    }
  }, []);

  if (status === "checking") return null;

  const buttonClass =
    className ??
    "inline-flex h-9 items-center justify-center gap-1.5 rounded-lg border border-line-strong bg-surface-2 px-3.5 text-sm font-medium text-fg transition-colors hover:bg-surface-3 disabled:cursor-not-allowed disabled:opacity-50";

  return (
    <div className="inline-flex flex-col items-start gap-1">
      {status === "unsupported" && (
        <p className="text-sm text-muted">This browser does not support push alerts.</p>
      )}
      {status === "denied" && (
        <p className="text-sm text-muted">
          Notifications are blocked for this site. Allow them in your browser settings to get push
          alerts.
        </p>
      )}
      {(status === "idle" || status === "working") && (
        <button type="button" className={buttonClass} onClick={subscribe} disabled={status === "working"}>
          {status === "working" ? "Enabling…" : "Enable push alerts"}
        </button>
      )}
      {status === "subscribed" && (
        <div className="flex items-center gap-2">
          <span className="text-sm">Push alerts enabled</span>
          <button type="button" className={buttonClass} onClick={sendTest}>
            Send test
          </button>
        </div>
      )}
      {message && (
        <p className="text-sm text-muted" role="status">
          {message}
        </p>
      )}
    </div>
  );
}
